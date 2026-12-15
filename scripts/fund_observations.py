"""Comparable ETF prices, indicative values and previous NAVs for research and publication."""
from __future__ import annotations

from datetime import date, datetime, time
from hashlib import sha256
import math
import re
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core import tax_rules
    from .quote_sessions import closing_quote_available, valid_iso_date
else:
    from gir_core import tax_rules
    from quote_sessions import closing_quote_available, valid_iso_date

SSE_LOTS = "https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml"
HUABAO_INCOME = "https://www.fsfund.com/fund/511990/fundDetail.shtml"
HEALTH_TAX = "https://fgk.chinatax.gov.cn/zcfgk/c102416/c5202544/content.html"
SYNC = re.compile(r"(\d\d/\d\d) (\d\d:\d\d) 官收 ([\d.]+) 元，对比同刻参考净值（IOPV）([\d.]+) 元")
PREVIOUS = re.compile(r"(\d\d/\d\d) 官收 ([\d.]+) 元，对比 (\d\d/\d\d) 官净 ([\d.]+) 元差幅")
ONSHORE_LOTS = {"reverse_repo": ("511360", "511880"), "convertible_bonds": ("511180", "511380")}


def positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def dated_stamp(value):
    try:
        result = datetime.fromisoformat(str(value))
        return result if result.tzinfo is not None else None
    except ValueError:
        return None


def premium_observation(etf, day, cutoff=None):
    """Read an explicit same-instant observation or migrate a dated legacy catalogue assertion."""
    obs = etf.get("premium_observation") or etf.get("iopv_observation")
    if obs is None:
        note = str(etf.get("premium_note") or "")
        match = SYNC.search(note)
        if not match or not isinstance(day, str) or day != etf.get("updated_at"):
            return None
        mmdd, clock, price, value = match.groups()
        if day[5:].replace("-", "/") != mmdd:
            return None
        at = f"{day}T{clock}:00+08:00"
        try:
            price, value = float(price), float(value)
        except ValueError:
            return None
        obs = dict(close=price, iopv=value, observed_at=at, iopv_at=at,
                   source=f"当期基金目录 {etf.get('code', '')} 收盘及同刻参考净值记录",
                   source_kind="catalogue_observation", currency="CNY")
    if not isinstance(obs, dict):
        return None
    at = dated_stamp(obs.get("observed_at"))
    nav_at = dated_stamp(obs.get("iopv_at"))
    horizon = dated_stamp(cutoff) if cutoff else None
    received = dated_stamp(obs.get("received_at")) if "received_at" in obs else None
    if cutoff and (not horizon or not at or at > horizon or received and received > horizon):
        return None
    if "received_at" in obs and (not received or not at or received < at):
        return None
    if (not at or not nav_at or at != nav_at or at.date().isoformat() != day
            or not positive(obs.get("close")) or not positive(obs.get("iopv"))
            or not isinstance(obs.get("source"), str) or not obs["source"].strip() or not obs.get("currency")):
        return None
    return {**obs, "premium_pct": (obs["close"] / obs["iopv"] - 1) * 100}


def fund_source_publisher(url):
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    if not host:
        return None
    parts = host.split(".")
    two = ".".join(parts[-2:])
    domain = (
        ".".join(parts[-3:]) if two in {"com.cn", "com.hk", "co.uk", "org.uk"} else two
    )
    groups = {
        "gtimg.cn": "tencent",
        "gtimg.com": "tencent",
        "qq.com": "tencent",
        "tencent.com": "tencent",
        "yahoo.com": "yahoo",
        "yahooapis.com": "yahoo",
        "yimg.com": "yahoo",
        "sina.com.cn": "sina",
        "sina.cn": "sina",
        "sinajs.cn": "sina",
        "sina.com": "sina",
    }
    return groups.get(domain, domain)


def fund_source_receipts(sources, cutoff, *, not_before=None):
    receipts = []
    if cutoff is None or cutoff.tzinfo is None:
        return receipts
    for entry in sources:
        if not isinstance(entry, dict) or entry.get("issue") or entry.get("error"):
            continue
        try:
            url = urlsplit(entry.get("url", ""))
            stamp = datetime.fromisoformat(entry.get("received_at", ""))
            port = url.port
        except (TypeError, ValueError):
            continue
        digest = entry.get("response_sha256", "")
        status = entry.get("http_status", entry.get("status", 200))
        sse_fund_port = (url.hostname == "yunhq.sse.com.cn" and port == 32042
                         and re.fullmatch(r"/v1/sh1/dayk/5\d{5}", url.path)
                         and url.query == "select=date,open,high,low,close,volume,amount&begin=-10&end=-1" and not url.fragment)
        if (url.scheme == "https" and url.hostname and not url.username and not url.password and (port in (None, 443) or sse_fund_port)
                and type(status) is int and 200 <= status < 300
                and stamp.tzinfo is not None and stamp <= cutoff and (not_before is None or stamp >= not_before)
                and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
            receipts.append({"host": url.hostname, "url": entry["url"],
                             "received_at": entry["received_at"], "response_sha256": digest,
                             **{field: entry[field] for field in ("observation_date", "ft_request", "nav_identity",
                                                                  "price_identity", "liquidity_identity") if field in entry}})
    return receipts


def _fund_source_scope(record, cutoff):
    # The acquisition code owns listing/currency and product-to-source mappings.
    if __package__:
        from . import non_equity_funds as funds
    else:
        import non_equity_funds as funds
    horizon = cutoff if isinstance(cutoff, datetime) else dated_stamp(cutoff)
    channel = record.get("channel")
    venue_info = funds.VENUES.get(channel) if isinstance(channel, str) else None
    day = valid_iso_date(record.get("day"))
    code = record.get("code")
    if (not horizon or horizon.tzinfo is None or not venue_info or record.get("currency") != venue_info[1]
            or not day or not isinstance(code, str) or not code):
        return None
    return funds, horizon, venue_info[0], code, day


def _price_query_covers_day(url, day, zone):
    query = parse_qs(url.query)
    if url.hostname == "query1.finance.yahoo.com":
        if query.get("interval") != ["1d"] or any(len(query.get(k, ())) != 1 for k in ("period1", "period2")):
            return False
        try:
            # Noon is inside the requested session, including half-day closes.
            midpoint = datetime.combine(date.fromisoformat(day), time(12), ZoneInfo(zone)).timestamp()
            return int(query["period1"][0]) <= midpoint < int(query["period2"][0])
        except ValueError:
            return False
    if url.hostname == "api.nasdaq.com":
        return (query.get("assetclass") == ["etf"] and len(query.get("fromdate", ())) == len(query.get("todate", ())) == 1
                and bool(valid_iso_date(query["fromdate"][0])) and bool(valid_iso_date(query["todate"][0]))
                and query["fromdate"][0] <= day <= query["todate"][0])
    return not query


def fund_close_receipts(record, cutoff, *, calendar_overrides=None):
    scope = _fund_source_scope(record, cutoff)
    if not scope or record.get("quality") != "双渠道收盘相符" or not positive(record.get("close")):
        return []
    funds, horizon, venue, code, day = scope
    captured = dated_stamp(record.get("quote_received_at"))
    if not captured or captured > horizon or not closing_quote_available(day, venue, captured.isoformat(), calendar_overrides):
        return []
    yahoo_symbol = funds.symbol_for(code, venue) if venue != "hk-stock" or code.isdecimal() else ""
    tencent_symbol = {"a-share": "sz" if code.startswith("1") else "sh", "hk-stock": "hk", "us-stock": "us"}.get(venue, "") + code
    routes = {("query1.finance.yahoo.com", f"/v8/finance/chart/{yahoo_symbol}")}
    if venue == "uk-stock":
        if code in funds.FT_UCITS_XID_MAP:
            routes.add(("markets.ft.com", "/data/chartapi/series"))
    else:
        routes.add(("qt.gtimg.cn", f"/q={tencent_symbol}"))
    if venue == "us-stock":
        routes.add(("api.nasdaq.com", f"/api/quote/{code}/historical"))
    receipts = []
    hkex_url = f"https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{date.fromisoformat(day):%y%m%d}e.htm" if venue == "hk-stock" else None
    for receipt in fund_source_receipts(record.get("price_sources") or (), captured):
        url = urlsplit(receipt["url"])
        if venue == "a-share" and receipt["url"] == funds.exchange_fund_price_url(code):
            identity = receipt.get("price_identity") or {}
            price_field = "close" if code.startswith("5") else "ss"
            if (identity == {"code": code, "currency": "CNY", "observation_date": day,
                             "field": price_field, "value": identity.get("value")}
                    and positive(identity.get("value")) and funds.close_match(record["close"], identity["value"], "CNY")
                    and receipt.get("observation_date") == day
                    and closing_quote_available(day, venue, receipt["received_at"], calendar_overrides)):
                receipts.append(receipt)
            continue
        if venue == "hk-stock" and receipt["url"] == hkex_url:
            identity = receipt.get("price_identity") or {}
            if (identity == {"code": code, "currency": "HKD", "observation_date": day,
                             "field": "hkex_close", "value": identity.get("value")}
                    and positive(identity.get("value")) and funds.close_match(record["close"], identity["value"], "HKD")
                    and receipt.get("observation_date") == day
                    and closing_quote_available(day, venue, receipt["received_at"], calendar_overrides)):
                receipts.append(receipt)
            continue
        if url.hostname == "markets.ft.com" and (venue != "uk-stock" or code not in funds.FT_UCITS_XID_MAP
                or receipt.get("ft_request") != {"fund_code": code, "xid": funds.FT_UCITS_XID_MAP[code],
                                                 "response_label": code, "response_xid": funds.FT_UCITS_XID_MAP[code],
                                                 "response_exchange": "LSE", "response_currency": record["currency"],
                                                 "body_sha256": sha256(funds.ft_fund_price_request(code)).hexdigest()}):
            continue
        if ((url.hostname, unquote(url.path)) in routes
                and receipt.get("observation_date", day) == day
                and _price_query_covers_day(url, day, funds.VENUES[record["channel"]][2])
                and closing_quote_available(day, venue, receipt["received_at"], calendar_overrides)):
            receipts.append(receipt)
    if (len({fund_source_publisher(r["url"]) for r in receipts}) < 2
            or len({r["response_sha256"] for r in receipts}) < 2):
        return []
    return receipts


def fund_nav_receipts(record, cutoff, *, calendar_overrides=None):
    scope = _fund_source_scope(record, cutoff)
    if not scope or not positive(record.get("nav")) or record.get("last_nav_date") != record.get("day"):
        return []
    funds, horizon, venue, code, day = scope
    urls = set()
    if venue == "hk-stock" and code in funds.non_equity_hk_nav.URL:
        urls.add(funds.non_equity_hk_nav.URL[code])
    elif venue in {"us-stock", "uk-stock"} and code in funds.ISHARES:
        urls.add("https://www.ishares.com/" + funds.ISHARES[code])
    elif venue == "us-stock":
        if code in funds.SSGA_NAV_CODES:
            urls.add(funds.market_observations.SSGA + code.lower() + ".xlsx")
        if code in funds.VANGUARD_NAV_CODES:
            urls.add(funds.VANGUARD_PROFILE + code.lower())
        extra = {"GLD": funds.commodities.GLD_ARCHIVE, "GDX": funds.non_equity_us_nav.VANECK,
                 "SMH": funds.non_equity_us_nav.VANECK_SMH, "USFR": funds.non_equity_us_nav.WISDOMTREE}
        if code in extra:
            urls.add(extra[code])
    receipts = []
    for receipt in fund_source_receipts(record.get("nav_sources") or (), horizon):
        observed = receipt.get("observation_date") if venue == "a-share" else receipt.get("observation_date", day)
        if venue == "a-share":
            identity = _official_nav_identity(funds, receipt, code, venue, record["currency"])
            latest_capture = "official_nav_references" in record or "nav_identity" in receipt
            legacy_pcf = (not latest_capture and funds.domestic_nav_fields(code).get(receipt["url"]) == "NAV"
                          and observed == day)
            current_match = identity and (identity["observation_date"], identity["value"]) == (day, record["nav"])
            if ((legacy_pcf or current_match)
                    and closing_quote_available(day, venue, receipt["received_at"], calendar_overrides)):
                receipts.append(receipt)
            continue
        if code in funds.VANGUARD_NAV_CODES and (
            code in funds.SATELLITE_VANGUARD_NAV or "nav_identity" in receipt or code in {"VOO", "VTI", "VUG", "VTV", "VIG"}
        ) and receipt.get("nav_identity") != {
            "code": code, "currency": "USD", "observation_date": day,
            "field": "navPrice", "value": record["nav"],
        }:
            continue
        if code in funds.ISHARES_EQUITY_NAV_CODES or code in funds.ISHARES and "nav_identity" in receipt:
            identity = _official_nav_identity(funds, receipt, code, venue, record["currency"])
            if not identity or (identity["observation_date"], identity["value"]) != (day, record["nav"]):
                continue
        if (receipt["url"] in urls and observed == day
                and closing_quote_available(day, venue, receipt["received_at"], calendar_overrides)):
            receipts.append(receipt)
    return receipts


def _official_nav_identity(funds, receipt, code, venue, currency):
    field = funds.official_nav_fields(code, venue).get(receipt["url"])
    observed = valid_iso_date(receipt.get("observation_date"))
    identity = receipt.get("nav_identity")
    if not (field and observed and isinstance(identity, dict) and positive(identity.get("value"))):
        return None
    expected = {"code": code, "currency": currency, "observation_date": observed, "field": field, "value": identity["value"]}
    return identity if identity == expected else None


def latest_official_reference(record, cutoff, *, calendar_overrides=None):
    scope = _fund_source_scope(record, cutoff)
    if not scope:
        return None
    funds, horizon, venue, code, target_day = scope
    if not funds.official_nav_fields(code, venue):
        return None
    references = []
    for receipt in fund_source_receipts(record.get("official_nav_references") or (), horizon):
        identity = _official_nav_identity(funds, receipt, code, venue, record["currency"])
        if not identity:
            continue
        day = identity["observation_date"]
        if day <= target_day and closing_quote_available(day, venue, receipt["received_at"], calendar_overrides):
            references.append((day, identity["value"], receipt))
    day = max((row[0] for row in references), default=None)
    available = [(value, receipt) for date_key, value, receipt in references if date_key == day]
    if not available or len({value for value, _ in available}) != 1:
        return None
    return {"day": day, "value": available[0][0], "currency": record["currency"], "sources": [receipt for _, receipt in available]}


def official_fund_turnover(record, cutoff, *, calendar_overrides=None):
    scope = _fund_source_scope(record, cutoff)
    if not scope:
        return None
    funds, horizon, venue, code, day = scope
    if day != funds.target(venue, horizon, calendar_overrides or []):
        return None
    if venue == "a-share":
        quote_url = funds.exchange_fund_price_url(code)
        expected_ccy = "CNY"
        source_unit = "元" if code.startswith("5") else "万元"
    elif venue == "hk-stock":
        quote_url = f"https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{date.fromisoformat(day):%y%m%d}e.htm"
        expected_ccy = "HKD"
        source_unit = "港元"
    else:
        return None
    if not quote_url:
        return None
    for receipt in fund_source_receipts((record.get("exchange_liquidity"),), horizon):
        identity = receipt.get("liquidity_identity")
        if receipt["url"] != quote_url or not isinstance(identity, dict):
            continue
        value = identity.get("value")
        if (type(value) in (int, float) and math.isfinite(value) and value >= 0
                and identity == {"code": code, "currency": expected_ccy, "observation_date": day, "field": "turnover", "value": value}
                and receipt.get("observation_date") == day
                and closing_quote_available(day, venue, receipt["received_at"], calendar_overrides)):
            return {"status": "verified", "day": day, "value": value, "currency": expected_ccy, "source": receipt,
                    "source_unit": source_unit}
    return None


def current_fund_evidence(record, cutoff):
    close = "缺少"
    if positive(record.get("close")):
        close = "凭证齐" if fund_close_receipts(record, cutoff) else "部分"
    try:
        nav_day = date.fromisoformat(record["last_nav_date"])
        target_day = date.fromisoformat(record["day"])
    except (KeyError, TypeError, ValueError):
        nav_day = target_day = None
    if nav_day and nav_day < target_day:
        nav = "只有旧值"
    elif positive(record.get("nav")):
        confirmed = fund_nav_receipts(record, cutoff)
        nav = "凭证齐" if confirmed else "部分"
    else:
        nav = "缺少"
    fee = "部分" if re.search(r"\d\s*[%％]", str(record.get("fee"))) else "缺少"
    return close, nav, fee


def selected_premium_evidence(record, observation, basis, cutoff):
    """Retain proof for the exact price and comparison basis selected by the model."""
    horizon = dated_stamp(cutoff)
    close_receipts = fund_close_receipts(record, horizon)
    nav_receipts = fund_nav_receipts(record, horizon)
    close_status = "凭证齐" if close_receipts else "部分" if positive(record.get("close")) else "缺少"
    if observation:
        # The inventory receipt only verifies the closing price it actually contains.
        if not positive(record.get("close")) or not math.isclose(record["close"], observation["close"], rel_tol=0, abs_tol=0.0005):
            close_status, close_receipts = "待核", []
        # An indicative value can be displayed as a reference. This archive has no direct IOPV evidence.
        kind = str(observation.get("source_kind") or "")
        return {
            "basis": "catalogue_iopv" if kind == "catalogue_observation" else "dated_iopv",
            "observation_at": observation["observed_at"], "comparison_value": observation["iopv"],
            "close_value": observation["close"], "close_receipts": close_receipts, "close_status": close_status,
            "comparison_receipts": [],
        }
    selected_nav = basis == "verified_nav"
    comparable_sources = []
    if selected_nav and nav_receipts and close_receipts:
        selected = record.get("deviation_pct")
        calculated = (record["close"] / record["nav"] - 1) * 100
        if type(selected) in (int, float) and math.isclose(round(selected, 2), round(calculated, 2), abs_tol=0.0001):
            comparable_sources = nav_receipts
    return {
        "basis": "same_day_nav" if selected_nav else "missing",
        "observation_at": record.get("day"), "close_value": record.get("close"),
        "close_receipts": close_receipts, "close_status": close_status,
        "comparison_value": record.get("nav") if selected_nav else None,
        "comparison_receipts": comparable_sources,
    }


def fund_view(row, day, cutoff=None):
    observation = premium_observation(row, day, cutoff)
    out = dict(row)
    if observation:
        out["premium_observation"] = observation
    match = PREVIOUS.search(str(row.get("premium_note") or ""))
    if not observation and match and match[1] != match[3]:
        price, nav = float(match[2]), float(match[4])
        if positive(nav) and positive(price):
            if row.get("code") == "511990":
                out["premium_note"] = (f"{match[1]} 收盘 {price:g} 元。管理人按百份公布已实现收益，"
                                       "该指标与场内每份成交价单位不同。当日同刻净值与折溢价待核。")
                original = f"{match[3]} 官方单位净值 {match[4]} 元"
                out["aum"] = str(row.get("aum") or "").replace(
                    original, f"{match[3]} 管理人公布每百份已实现收益 {match[4]} 元")
                out["income_reference"] = {"unit": "元/百份", "value": nav, "source_url": HUABAO_INCOME}
            else:
                note = str(row["premium_note"])
                risks = []
                if "暂停申购" in note:
                    risks.append("原刊记录暂停申购，最新开放状态以管理人公告为准。")
                if "拟议退市" in note:
                    risks.append("深市 LOF 场内退出规则仍属提案，须跟进正式规则与基金公告。")
                out["premium_note"] = (f"{match[1]} 收盘 {price:g} 元，相对 {match[3]} 公布净值 {nav:g} 元"
                                       f"变动 {(price/nav-1)*100:+.2f}%。当日同刻参考净值与折溢价待核。"
                                       + "".join(risks))
                out["prior_nav_comparison"] = {"price_day": match[1], "close": price, "nav_day": match[3], "nav": nav}
                out["prior_nav_change_pct"] = (price / nav - 1) * 100
                secondary = str(row.get("yield_or_pe") or "")
                if match[3] in secondary and "单位净值" in secondary and "溢价扩至" in secondary:
                    out["yield_or_pe"] = out["premium_note"]
            if out.get("premium_status") == "normal":
                out["premium_status"] = "watch"
    return out


def lot_text(code, quotes, day):
    q = quotes.get(code, {})
    if q.get("latest_date") != day or q.get("currency") != "CNY" or q.get("stale") is not False or not positive(q.get("latest_close")):
        return f"{code} 每手 100 份，单价与金额待核"
    price = q["latest_close"]
    return f"{code} 每手 100 份 × {price:g} 元 ≈ {100*price:,.2f} 元（{day} 收盘，未计费用）"


def health_deduction(*, income, annual_premium, eligible_months):
    """Withholding for self-purchased eligible health insurance after submitting the policy."""
    if income not in {"salary", "continuous_labor"} or not positive(annual_premium):
        return None
    if type(eligible_months) is not int or not 0 <= eligible_months <= 12:
        raise ValueError("可扣除月份须为 0 至 12")
    return min(annual_premium / 12, 200) * eligible_months


def _cross_day_channel_view(channel, fund, day):
    """Correct legacy LOF claims only when the ETF has an explicitly dated prior-NAV comparison."""
    basis = PREVIOUS.search(str(fund.get("premium_note") or ""))
    prior = fund.get("prior_nav_comparison") or {}
    if basis:
        prior = {"price_day":basis[1],"close":float(basis[2]),"nav_day":basis[3],"nav":float(basis[4])}
    if not prior or fund.get("updated_at") != day or prior["price_day"] == prior["nav_day"]:
        return channel
    close, nav = prior["close"], prior["nav"]
    if not positive(close) or not positive(nav):
        return channel
    closing_pct = f"{(close / nav - 1)*100:+.2f}%"
    def correct(value):
        if isinstance(value, dict):
            return {k: correct(v) for k,v in value.items()}
        if isinstance(value, list):
            return [correct(item) for item in value]
        if not isinstance(value, str):
            return value
        compared = closing_pct
        noon = re.search(r"11:30 午收 ([0-9.]+) 元", value)
        if noon and prior["nav_day"] in value:
            compared = f"{(float(noon[1]) / nav - 1)*100:+.2f}%"
        if compared not in value or "溢价" not in value:
            return value
        output = re.sub(r"(?:仍)?溢价(?:再扩至|扩至|高达)?\s*" + re.escape(compared),
                        f"跨日差幅 {compared}（同刻折溢价待核）", value)
        return re.sub(r"二级市场多付的 [0-9.]+% 溢价会直接变成永久亏损[！!]",
                      "持有人承担成交价偏离同刻净值的风险，跨日差幅不能确定实际损失。", output)
    return correct(channel)


def qdii_comparison_items(catalog):
    """Read the active comparison table, including the legacy nested storage shape."""
    if not isinstance(catalog, dict):
        return []
    table = catalog.get("qdii_channel_comparison")
    if table is None:
        table = next((row.get("qdii_channel_comparison") for row in catalog.get("channels") or []
                      if isinstance(row, dict) and row.get("id") == "qdii_mrf"), None)
    return [row for row in table if isinstance(row, dict)] if isinstance(table, list) else []


def comparison_note_without_old_quote(value):
    """Keep limit, document and trading-rule notes apart from the selected price evidence."""
    clauses = re.findall(r"[^。；\n]+[。；]?", str(value or ""))
    return " ".join(clause.strip().rstrip("；") for clause in clauses if not (
        re.search(r"IOPV|(?:收盘|同刻)(?:参考)?净值|场内对照日期", clause, re.I)
        or re.search(r"折溢价|折价|溢价", clause) and re.search(r"\d(?:\.\d+)?\s*[%％]", clause)
    ))


_REFERENCE_QUOTE = re.compile(
    r"(?<!\d)(\d{6})\s+(\d{2}/\d{2}) (\d{2}:\d{2})\s+收盘\s*(\d+(?:\.\d+)?)\s*元，"
    r"同刻参考净值(?:（IOPV）)?\s*(\d+(?:\.\d+)?)\s*元，折溢价\s*([+-]?\d+(?:\.\d+)?)%"
)


def _catalogue_comparison(item, code, day, cutoff, observation, *, single):
    """An indication needs a dated, code-specific source. Never promote it to a NAV receipt."""
    matches = [m for m in _REFERENCE_QUOTE.finditer(str(item.get("on_exchange_premium_note") or ""))
               if m[1] == code]
    if len(matches) != 1 or not valid_iso_date(day):
        return None
    m = matches[0]
    at = dated_stamp(f"{day}T{m[3]}:00+08:00")
    horizon = dated_stamp(cutoff)
    if (not at or m[2] != day[5:].replace("-", "/")
            or cutoff and (not horizon or at > horizon)):
        return None
    venue = "sh" if code.startswith("5") else "sz"
    if f"https://qt.gtimg.cn/q={venue}{code}" not in (item.get("source_urls") or ()):
        return None
    close, iopv, claimed = (float(m[k]) for k in (4, 5, 6))
    if (not positive(close) or not positive(iopv) or not math.isfinite(claimed)
            or abs((close / iopv - 1) * 100 - claimed) > .005):
        return None
    if single and item.get("on_exchange_premium_pct") != claimed:
        return None
    if observation and (close != observation["close"] or iopv != observation["iopv"]
                        or at != dated_stamp(observation["observed_at"])
                        or observation.get("currency") != "CNY"):
        return None
    return claimed, m[0] + "。"


def commodity_channel_disclosures(channel):
    """Keep standing access and withholding rules separate from changing fund notes."""
    rules = list(channel.get("rules_and_redlines") or [])
    sources = list(channel.get("tax_sources") or [])
    notices = (
        (
            (tax_rules.CHANNEL_SHUTDOWN_EFFECTIVE_DATE, "纸黄金"),
            f"工行自 {tax_rules.CHANNEL_SHUTDOWN_EFFECTIVE_DATE} 日终清算起停办代理上金所个人贵金属竞价交易业务。"
            "纸黄金也不列入新增渠道。银行积存金另按产品协议核对。",
            "工行停办公告", "https://www.sh.icbc.com.cn/page/1243135845339447296.html",
        ),
        (
            ("1446(f)", "PTP", f"{tax_rules.IRS_1446F_GROSS_PROCEEDS_WHT:.0%}"),
            "非美国投资者转让适用美国税法第 1446(f) 条的公开交易合伙企业（PTP）权益时，"
            f"如无适用例外，经纪商一般按转让实现总额预扣 {tax_rules.IRS_1446F_GROSS_PROCEEDS_WHT:.0%}。"
            "即使卖出亏损也可能被预扣，交易前先确认产品结构和例外条款。",
            "美国国税局第515号出版物", "https://www.irs.gov/publications/p515",
        ),
    )
    for markers, text, label, url in notices:
        if not any(all(marker in rule for marker in markers) for rule in rules):
            rules.append(text)
        if not any(isinstance(src, dict) and src.get("url") == url for src in sources):
            sources.append({"label": label, "url": url})
    return {**channel, "rules_and_redlines": rules, "tax_sources": sources}


def channels_view(catalog, etfs, manifest, day, cutoff=None):
    if not catalog:
        return catalog
    by_code = {r["code"]: r for r in etfs}
    quotes = {q["code"]: q for q in (manifest or {}).get("catalog", []) if q.get("id") == "etf_" + str(q.get("code"))}
    rows = []
    for item in catalog.get("channels", []):
        ch = dict(item)
        cid = ch.get("id")
        ch.pop("qdii_channel_comparison", None)
        if cid in ONSHORE_LOTS:
            lots = "；".join(lot_text(code, quotes, day) for code in ONSHORE_LOTS[cid])
            entry = "逆回购 1,000 元起" if cid == "reverse_repo" else "普通证券账户可交易场内转债 ETF，个券准入另核"
            ch.update(min_threshold=f"{entry}。{lots}。场外基金起购金额以销售份额规则为准。",
                      short_threshold=entry+"；场内 ETF 按每手 100 份计价")
            if cid == "convertible_bonds":
                ch["how_to_buy_steps"] = [
                    {**step, "detail": step["detail"].replace("百元起T+0", "按每手100份计价，可当日回转")}
                    for step in ch.get("how_to_buy_steps", [])]
            ch["tax_sources"] = [*(ch.get("tax_sources") or []), {"label": "上交所竞价申报单位 3.3.8", "url": SSE_LOTS}]
        if cid == "tax_advantaged_accounts":
            full = health_deduction(income="salary", annual_premium=2400, eligible_months=12)
            december = health_deduction(income="salary", annual_premium=2400, eligible_months=0)
            eligibility = ("个人养老金按自然年实际缴费据实扣除，年度上限 12,000 元。"
                           "自行购买合规税优健康险的工资薪金或连续性劳务所得者，向扣缴单位交保单凭证后次月起按月扣除，"
                           f"每月最多 200 元，全年最多 {full:,.0f} 元。12 月首次交凭证，当年按此路径可扣 {december:g} 元。"
                           "经营所得者按实际经营所得申报方式和主管机关规定另核。")
            ch.update(beginner_one_liner=eligibility, today_alert=eligibility, short_threshold="个人养老金及税优健康险分别核算")
            ch["how_to_buy_steps"] = [
                {**step, "detail": eligibility if "健康险再抵" in step["detail"] else step["detail"]}
                for step in ch.get("how_to_buy_steps", [])]
            ch["rules_and_redlines"] = [eligibility if "2,400" in rule and "缴存" in rule else rule for rule in ch.get("rules_and_redlines", [])]
            ch["tax_sources"] = [*(ch.get("tax_sources") or []), {"label": "税优健康险扣除规则", "url": HEALTH_TAX}]
        if cid == "commodity_etfs":
            ch = _cross_day_channel_view(ch, by_code.get("161226", {}), day)
            ch = commodity_channel_disclosures(ch)
        rows.append(ch)
    comparisons = []
    for item in qdii_comparison_items(catalog):
        codes = list(dict.fromkeys(re.findall(r"(?<!\d)\d{6}(?!\d)", str(item.get("on_exchange_code", "")))))
        notes, values, indicative = [], [], []
        for code in codes:
            record = by_code.get(code, {})
            obs = premium_observation(record, day, cutoff)
            proof = selected_premium_evidence(record, obs, None, cutoff) if obs else {}
            if obs and proof.get("comparison_receipts") and proof.get("close_receipts"):
                values.append(obs["premium_pct"])
                notes.append(f"{code} {obs['observed_at'][:16].replace('T',' ')} 成交 {obs['close']:g} / "
                             f"同刻参考净值 {obs['iopv']:g}，折溢价 {obs['premium_pct']:+.2f}%（{obs['source']}）。")
                continue
            ref = _catalogue_comparison(item, code, day, cutoff, obs, single=len(codes) == 1)
            if ref and (not record or obs):
                values.append(ref[0])
                notes.append(ref[1])
                indicative.append(code)
            else:
                notes.append(f"{code} 当期同刻折溢价待核。")
        prem_note = " ".join(notes) or "仅列场外份额，场内折溢价不适用。"
        prem_pct = values[0] if len(codes) == len(values) == 1 else None
        paired_avail = bool(values)
        comparisons.append({
            **item,
            "on_exchange_premium_note": prem_note,
            "on_exchange_premium_pct": prem_pct,
            "paired_iopv_available": paired_avail,
            "indicative_codes": indicative,
            "comparison_day": day,
            "verification_note": comparison_note_without_old_quote(item.get("verification_note")),
            "risk_note": comparison_note_without_old_quote(item.get("risk_note"))
                         or "场内临停、申购和赎回按各自的正式公告核对。",
        })
    return {**catalog, "channels": rows, "qdii_channel_comparison": comparisons}

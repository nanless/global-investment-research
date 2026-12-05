"""Read the four market risk conditions consistently at one edition's cutoff."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import math
import re


if __package__:
    from .gir_core.calendars import target_open
    from .source_links import is_https_source
else:
    from gir_core.calendars import target_open
    from source_links import is_https_source


def _number(*values):
    for value in values:
        if value is None or isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (ValueError, TypeError, OverflowError):
            continue
        if math.isfinite(number):
            return number
    return None


def _fmt(value, digits=2, unit=""):
    return "—" if value is None else f"{value:.{digits}f}{unit}"


@dataclass(frozen=True)
class Condition:
    label: str
    reading: str
    observation: str
    rule: str
    reached: bool | None
    percent: float
    value: float | None = None

    @property
    def tone(self) -> str:
        return {True: "red", False: "green", None: "neutral"}[self.reached]

    @property
    def status(self) -> str:
        return {True: "达到本刊条件", False: "未达到本刊条件", None: "资料待核"}[self.reached]


def _compare(value, threshold, *, lower=False):
    if threshold is None or value is None:
        return None, 0
    if lower and threshold < 0:  # Dollar/yen falling: compare the signed three-day move.
        fraction = value / threshold
    elif threshold > 0:
        fraction = (threshold / value if value > 0 else 1) if lower else value / threshold
    else:
        return None, 0
    reached = value < threshold if lower else value > threshold
    return reached, max(0.0, min(100.0, 100 * fraction))


def _fx_three_day_change(rules: dict, cutoff_text: str | None) -> tuple[float | None, str]:
    """Recompute USD/JPY at one fixing or close, using only evidence known by cutoff."""
    missing = (None, "三日变动待核")
    evidence = rules.get("usdjpy_3d_evidence")
    if not isinstance(evidence, dict) or not is_https_source(evidence.get("source_url"), published_source=True, direct=True):
        return missing
    zone_name, clock = evidence.get("timezone"), evidence.get("local_time")
    price_type = evidence.get("price_type")
    if not isinstance(price_type, str) or not price_type.strip():
        return missing
    if not isinstance(clock, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock):
        return missing
    try:
        zone = ZoneInfo(zone_name)
        cutoff = datetime.fromisoformat((cutoff_text or "").replace("Z", "+00:00"))
        available = datetime.fromisoformat((evidence.get("available_at") or "").replace("Z", "+00:00"))
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return missing
    if cutoff.tzinfo is None or available.tzinfo is None or available > cutoff:
        return missing

    # This source's weekday observations, with documented calendar exceptions.
    closures = evidence.get("closed_dates", [])
    if not isinstance(closures, list) or any(not _day(day) for day in closures):
        return missing
    if closures and not is_https_source(evidence.get("calendar_url"), published_source=True, direct=True):
        return missing
    closed = set(closures)
    is_ecb = evidence.get("source_url") == "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
    if is_ecb and any(target_open(date.fromisoformat(value)) for value in closed):
        return missing
    if is_ecb and "received_at" in evidence and evidence["received_at"] != evidence.get("available_at"):
        return missing
    local_cutoff = cutoff.astimezone(zone)
    fixing_time = time.fromisoformat(clock)
    day = local_cutoff.date()
    if local_cutoff.time() < fixing_time:
        day -= timedelta(days=1)
    dates = []
    while len(dates) < 4:
        if (target_open(day) if is_ecb else day.weekday() < 5 and day.isoformat() not in closed):
            dates.append(day)
        day -= timedelta(days=1)
    end_day, start_day = dates[0], dates[3]
    if available < datetime.combine(end_day, fixing_time, zone):
        return missing

    shared = ("source_url", "timezone", "local_time", "price_type")
    prices = []
    for key, expected_day in (("start", start_day), ("end", end_day)):
        point = evidence.get(key)
        if not isinstance(point, dict) or point.get("date") != expected_day.isoformat():
            return missing
        if any(point.get(field, evidence[field]) != evidence[field] for field in shared):
            return missing
        price = _number(point.get("price"))
        if price is None or price <= 0:
            return missing
        prices.append(Decimal(str(point["price"])))
    change = 100 * (prices[1] - prices[0]) / prices[0]
    result = _number(change)
    if result is None:
        return missing
    recorded = rules.get("usdjpy_3d_change_pct")
    if recorded is not None:
        number = _number(recorded)
        if number is None or not math.isclose(number, result, rel_tol=1e-12, abs_tol=1e-12):
            return missing
    shown = f"{change:+.2f}"
    threshold = _number(rules.get("usdjpy_3d_drop_brake_pct"))
    if threshold is not None and Decimal(shown) == Decimal(str(threshold)) and Decimal(shown) != change:
        shown = f"{change:+f}".rstrip("0").rstrip(".")
    note = (f"三日变动 {shown}%（{start_day} 的 {prices[0]} 至 {end_day} 的 {prices[1]}，"
            f"均为 {zone_name} {clock}）")
    return result, note


def conditions(equity, gold):
    links = equity.get("cross_market_linkages") or {}
    rules = links.get("crisis_correlation_brake") or {}
    rates = links.get("rates_fx_chain") or {}
    us_rates = (equity.get("rates_bonds_core") or {}).get("us_rates") or {}
    markets = equity.get("markets") or {}
    us = markets.get("us_stock") or {}

    quote = next((row for row in (us.get("index_matrix") or [])
                  if isinstance(row, dict) and row.get("id") == "idx_VIX"), {})
    vix = _number(rules.get("vix_close"), gold.get("vix_close"))
    line = _number(rules.get("vix_brake_threshold"))
    closed = gold.get("vix_10d_session_closes") or []
    dated = [(_day(row.get("date")), _number(row.get("close"))) for row in closed if isinstance(row, dict)]
    quote_value = _number(quote.get("value"))
    quote_day = _day(quote.get("observation_date"))
    closes_agree = quote_value is None or quote_value == vix
    if not closes_agree:
        quote_day = None
    prior = None
    # The validated gold snapshot holds the consecutive Cboe daily observations.
    # A live quote, a high or an unrelated old close cannot complete this pair.
    if (closes_agree and len(dated) >= 2 and all(day and val is not None and val > 0 for day, val in dated)
            and all(a[0] < b[0] for a, b in zip(dated, dated[1:]))
            and dated[-1][1] == vix and (not quote_day or quote_day == dated[-1][0])):
        quote_day = dated[-1][0]
        prior = dated[-2][1]
    pair = min(vix, prior) if vix is not None and prior is not None else None
    reached, percent = _compare(pair, line)
    if reached is None and closes_agree and line is not None and vix is not None and 0 < vix <= line:
        reached = False
    observation = f"{quote_day or '日期待核'} 收盘"
    if prior is not None:
        observation += f"，前一观察日 {dated[-2][0]} 收于 {prior:.2f}"
    vix_card = Condition("VIX 波动率指数", _fmt(vix), observation,
                         f"连续两个交易日收盘均高于 {line:g} 点" if line is not None else "两日收盘观察线待核",
                         reached, percent, vix)

    fx = _number(rules.get("usdjpy_level"), rates.get("usd_jpy"), gold.get("usd_jpy"))
    move, fx_observation = _fx_three_day_change(rules, equity.get("as_of_cst"))
    limit = _number(rules.get("usdjpy_3d_drop_brake_pct"))
    limit = limit if limit is not None and limit < 0 else None
    reached, percent = _compare(move, limit, lower=True)
    fx_card = Condition("美元兑日元", _fmt(fx), fx_observation,
                        f"三日跌幅超过 {abs(limit):g}%" if limit is not None else "三日跌幅观察线待核",
                        reached, percent, fx)

    rate = _number(us_rates.get("us10y_pct"), rates.get("us10y_pct"), gold.get("us10y_pct"), us.get("us10y_pct"))
    estimate = gold.get("dfii10_implied_estimate") or {}
    day = _day(us_rates.get("us10y_observation_date") or rates.get("us10y_observation_date"))
    if not day and rate is not None and rate == _number(gold.get("us10y_pct")):
        day = _day(gold.get("us_nominal_treasury_observation_date"))
    if not day and rate is not None and rate == _number(estimate.get("nominal_pct")):
        day = _day(estimate.get("observation_date"))
    line = _number(rules.get("us10y_brake_pct"))
    reached, percent = _compare(rate, line)
    us_card = Condition("10 年期美债收益率", _fmt(rate, 2, "%"), f"{day or '日期待核'} 美国日线",
                        f"收益率高于 {line:g}%" if line is not None else "收益率观察线待核", reached, percent, rate)

    bal = _number(rates.get("hkma_agg_bal_hkd_100m"), (markets.get("hk_stock") or {}).get("hkma_agg_bal_hkd_100m"))
    day = _day(rates.get("hkma_agg_bal_observation_date"))
    if not day:
        note = ((equity.get("policy_radars") or {}).get("hk_stock") or {}).get("peg_us_rate_valve") or ""
        match = re.search(r"(\d{1,2}月\d{1,2}日)收市总结余\s*([\d.]+)\s*亿港元", note)
        if match and bal is not None and _number(match[2]) == bal:
            day = match[1]
    line = _number(rules.get("hkma_agg_bal_brake_100m"))
    reached, percent = _compare(bal, line, lower=True)
    hk_card = Condition("香港银行体系总结余", _fmt(bal, 2, " 亿港元"), f"{day or '日期待核'} 收市余额",
                        f"本刊为港股设的条件为余额低于 {line:g} 亿港元" if line is not None else "港股观察线待核", reached, percent, bal)
    return {"vix": vix_card, "jpy": fx_card, "us10y": us_card, "hkma_bal": hk_card}


def _day(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None

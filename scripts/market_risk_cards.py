"""Read the four market risk conditions consistently at one edition's cutoff."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import gzip
import hashlib
import io
import json
import math
from pathlib import Path
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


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
    source_url: str = ""
    source_label: str = ""
    change_bp: float | None = None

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
        match = re.search(r"(\d{1,2})月(\d{1,2})日收市总结余\s*([\d.]+)\s*亿港元", note)
        if match and bal is not None and _number(match[3]) == bal:
            year_hint = str(equity.get("edition_id") or equity.get("as_of_cst") or "")[:4]
            if year_hint.isdigit():
                try:
                    day = date(int(year_hint), int(match[1]), int(match[2])).isoformat()
                except ValueError:
                    day = f"{match[1]}月{match[2]}日"
            else:
                day = f"{match[1]}月{match[2]}日"
    line = _number(rules.get("hkma_agg_bal_brake_100m"))
    reached, percent = _compare(bal, line, lower=True)
    hk_card = Condition("香港银行体系总结余", _fmt(bal, 2, " 亿港元"), f"{day or '日期待核'} 收市余额",
                        f"本刊为港股设的条件为余额低于 {line:g} 亿港元" if line is not None else "港股观察线待核", reached, percent, bal)
    return {"vix": vix_card, "jpy": fx_card, "us10y": us_card, "hkma_bal": hk_card}


def _us_mmddyyyy_to_iso(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", value.strip())
    if not m:
        return None
    try:
        return date(int(m[3]), int(m[1]), int(m[2])).isoformat()
    except ValueError:
        return None


def _extract_iso_day(text: str) -> str:
    m = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", text or "")
    return m.group(1) if m else ""


def _verified_material_bytes(materials_dir: Path, src: dict, cutoff_dt: datetime) -> bytes | None:
    url = src.get("url")
    digest = src.get("sha256")
    received = src.get("received_at")
    if not is_https_source(url, published_source=True, direct=True):
        return None
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        return None
    try:
        rec_dt = datetime.fromisoformat(str(received).replace("Z", "+00:00"))
    except ValueError:
        return None
    if rec_dt.tzinfo is None or rec_dt > cutoff_dt:
        return None
    gz_path = materials_dir / f"{digest}.gz"
    if not gz_path.is_file():
        return None
    try:
        raw = gzip.decompress(gz_path.read_bytes())
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest() != digest:
        return None
    expected_size = src.get("size")
    if isinstance(expected_size, int) and len(raw) != expected_size:
        return None
    return raw


def current_conditions(
    root: Path | None, equity: dict, gold: dict,
) -> tuple[dict[str, Condition], list[dict[str, float | str]] | None]:
    """Overlay byte-verified newer archived primary sources onto the four risk conditions without mutating frozen ledgers."""
    cards = dict(conditions(equity, gold))
    if root is None:
        return cards, None
    analysis_dir = Path(root) / "research" / "current-analysis"
    materials_dir = analysis_dir / "materials"
    if not analysis_dir.is_dir() or not materials_dir.is_dir():
        return cards, None
    try:
        formal_dt = datetime.fromisoformat(str(equity.get("as_of_cst") or "").replace("Z", "+00:00"))
    except ValueError:
        formal_dt = None

    links = equity.get("cross_market_linkages") or {}
    rules = links.get("crisis_correlation_brake") or {}
    vix_line = _number(rules.get("vix_brake_threshold"))
    us10y_line = _number(rules.get("us10y_brake_pct"))
    hkma_line = _number(rules.get("hkma_agg_bal_brake_100m"))

    best_vix: tuple[str, Condition, list[dict[str, float | str]]] | None = None
    best_us10y: tuple[str, Condition] | None = None
    best_hkma: tuple[str, Condition] | None = None

    for mf in sorted(analysis_dir.glob("*.json")):
        if mf.name == "latest-discovery.json":
            continue
        try:
            doc = json.loads(mf.read_text(encoding="utf-8"))
            rc_dt = datetime.fromisoformat(str(doc.get("research_cutoff") or "").replace("Z", "+00:00"))
        except (OSError, ValueError, TypeError):
            continue
        if rc_dt.tzinfo is None or (formal_dt is not None and formal_dt.tzinfo is not None and rc_dt <= formal_dt):
            continue
        sources = doc.get("sources")
        if not isinstance(sources, dict):
            continue
        for src in sources.values():
            if not isinstance(src, dict):
                continue
            url = str(src.get("url") or "")
            if (
                "cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv" in url
                or "par-yield-curve-rates-" in url
                or "/daily-monetary-statistics/" in url
            ):
                raw = _verified_material_bytes(materials_dir, src, rc_dt)
                if raw is None:
                    continue
                text = raw.decode("utf-8", errors="replace")
                if "VIX_History.csv" in url:
                    rows = []
                    for r in csv.DictReader(io.StringIO(text)):
                        d_iso = _us_mmddyyyy_to_iso(r.get("DATE"))
                        c_val = _number(r.get("CLOSE"))
                        if d_iso and c_val is not None and c_val > 0:
                            rows.append((d_iso, c_val))
                    if len(rows) >= 2 and all(a[0] < b[0] for a, b in zip(rows, rows[1:])):
                        obs_day, vix_val = rows[-1]
                        prior_day, prior_val = rows[-2]
                        frozen_day = _extract_iso_day(cards["vix"].observation)
                        if obs_day >= frozen_day and (best_vix is None or obs_day >= best_vix[0]):
                            pair = min(vix_val, prior_val)
                            reached, pct = _compare(pair, vix_line)
                            cond = Condition(
                                "VIX 波动率指数",
                                _fmt(vix_val),
                                f"{obs_day} Cboe 官方收盘，前一观察日 {prior_day} 收于 {prior_val:.2f}",
                                f"连续两个交易日收盘均高于 {vix_line:g} 点" if vix_line is not None else "两日收盘观察线待核",
                                reached,
                                pct,
                                vix_val,
                                source_url=url,
                                source_label="Cboe 日表原件",
                            )
                            tail_10 = [{"date": d, "close": c} for d, c in rows[-10:]]
                            best_vix = (obs_day, cond, tail_10)
                elif "home.treasury.gov/" in url and "par-yield-curve-rates-" in url:
                    t_rows = []
                    for r in csv.DictReader(io.StringIO(text)):
                        d_iso = _us_mmddyyyy_to_iso(r.get("Date"))
                        y10 = _number(r.get("10 Yr"))
                        if d_iso and y10 is not None:
                            t_rows.append((d_iso, y10))
                    if t_rows:
                        t_rows.sort(key=lambda item: item[0])
                        obs_day, rate_val = t_rows[-1]
                        chg_bp = round((rate_val - t_rows[-2][1]) * 100.0, 2) if len(t_rows) >= 2 else None
                        frozen_day = _extract_iso_day(cards["us10y"].observation)
                        if obs_day >= frozen_day and (best_us10y is None or obs_day >= best_us10y[0]):
                            reached, pct = _compare(rate_val, us10y_line)
                            cond = Condition(
                                "10 年期美债收益率",
                                _fmt(rate_val, 2, "%"),
                                f"{obs_day} 美国财政部官方日表",
                                f"收益率高于 {us10y_line:g}%" if us10y_line is not None else "收益率观察线待核",
                                reached,
                                pct,
                                rate_val,
                                source_url=url,
                                source_label="美国财政部原件",
                                change_bp=chg_bp,
                            )
                            best_us10y = (obs_day, cond)
                elif "www.hkma.gov.hk/" in url and "/daily-monetary-statistics/" in url:
                    m_day = re.search(r"/ms-(\d{4})(\d{2})(\d{2})/?$", url)
                    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
                    m_bal = re.search(r"Closing Aggregate Balance[^0-9]{0,40}([\d,]+)\s*mn", plain)
                    if m_day and m_bal:
                        try:
                            obs_day = date(int(m_day[1]), int(m_day[2]), int(m_day[3])).isoformat()
                            bal_100m = float(m_bal[1].replace(",", "")) / 100.0
                        except ValueError:
                            obs_day = ""
                            bal_100m = None
                        frozen_day = _extract_iso_day(cards["hkma_bal"].observation)
                        if obs_day and bal_100m is not None and obs_day >= frozen_day and (best_hkma is None or obs_day >= best_hkma[0]):
                            reached, pct = _compare(bal_100m, hkma_line, lower=True)
                            cond = Condition(
                                "香港银行体系总结余",
                                _fmt(bal_100m, 2, " 亿港元"),
                                f"{obs_day} 金管局公报收市余额",
                                f"本刊为港股设的条件为余额低于 {hkma_line:g} 亿港元" if hkma_line is not None else "港股观察线待核",
                                reached,
                                pct,
                                bal_100m,
                                source_url=url,
                                source_label="香港金管局原件",
                            )
                            best_hkma = (obs_day, cond)

    vix_10d = None
    if best_vix is not None:
        cards["vix"] = best_vix[1]
        vix_10d = best_vix[2]
    if best_us10y is not None:
        cards["us10y"] = best_us10y[1]
    if best_hkma is not None:
        cards["hkma_bal"] = best_hkma[1]
    return cards, vix_10d


def _day(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None

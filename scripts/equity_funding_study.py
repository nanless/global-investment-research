"""Test whether a dated funding series adds information to each local equity benchmark."""

from __future__ import annotations

import argparse
import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from statistics import mean
from urllib.request import Request

if __package__:
    from . import (
        market_observations as markets,
    )
    from . import (
        non_equity_credit as credit,
    )
    from . import (
        non_equity_rates as rates,
    )
    from . import (
        research_http,
    )
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import market_observations as markets
    import non_equity_credit as credit
    import non_equity_rates as rates
    import research_http
    from state_transaction import install_locked, state_read_lock, state_write_lock

UTC = timezone.utc  # noqa: UP017 - system Python compatibility
ROOT = Path(__file__).resolve().parents[1]
REPORT = Path("equity/state/equity_funding_study.json")
ARCHIVE = Path("equity/state/equity_funding_inputs")
LEGACY_METHOD = "funding-conditional-v1"
METHOD = "funding-conditional-v2"
ZERO_TOL = 1e-6
HKMA = "https://api.hkma.gov.hk/public/market-data-and-statistics/daily-monetary-statistics/daily-figures-monetary-base?offset=0&pagesize=1000&sortby=end_of_date&sortorder=desc"
SOURCES = {
    "a_share": (
        "境内三年期高评级中短票据信用利差",
        "基点",
        "在相同期限下，企业融资相对国债的成本。利差还包含流动性差异。",
    ),
    "hk_stock": (
        "港元银行体系贴现窗后总结余",
        "百万港元",
        "银行在金管局的结算资金。变化可来自货币发行、贴现窗及其他操作。",
    ),
    "us_stock": (
        "美国十年期与两年期国债收益率差",
        "基点",
        "长期与短期融资价格之差，同时受政策预期和期限溢价影响。",
    ),
}


def encode(obj):
    return (
        json.dumps(
            obj,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            separators=(",", ":"),
        )
        + "\n"
    ).encode()


def hk_series(raw):
    reply = json.loads(raw)
    if not reply["header"]["success"]:
        raise ValueError("金管局未返回成功状态")
    result = {}
    for row in reply["result"]["records"]:
        day = date.fromisoformat(row["end_of_date"]).isoformat()
        value = float(row["aggr_balance_af_disc_win"])
        if not isfinite(value) or value < 0 or day in result:
            raise ValueError("金管局总结余或日期无效")
        result[day] = value
    if not result:
        raise ValueError("未取得港元总结余")
    return result


def cash_state(day, series, dates, *, method_version=METHOD):
    if method_version == LEGACY_METHOD:
        # Legacy v1 replay: calendar-day cutoff and raw float comparison.
        cutoff = (date.fromisoformat(day) - timedelta(days=2)).isoformat()
        i = bisect_right(dates, cutoff) - 1
        if i < 5 or (date.fromisoformat(day) - date.fromisoformat(dates[i])).days > 10:
            return None
        delta = series[dates[i]] - series[dates[i - 5]]
        return (1 if delta > 0 else -1 if delta < 0 else 0), dates[i], delta

    # v2: uniform >= 2 funding-session lag (avoids Monday 1-session vs Tue-Fri 2-session skew),
    # bounded 5-session calendar span (<= 20d), and IEEE-754 zero deadband.
    i = bisect_left(dates, day) - 2
    if i < 5:
        return None
    day_d = date.fromisoformat(day)
    sig_d = date.fromisoformat(dates[i])
    base_d = date.fromisoformat(dates[i - 5])
    if (day_d - sig_d).days > 14 or (sig_d - base_d).days > 20:
        return None
    delta = round(series[dates[i]] - series[dates[i - 5]], 6)
    sign = 1 if delta > ZERO_TOL else -1 if delta < -ZERO_TOL else 0
    return sign, dates[i], delta


def score(panel, *, method_version=METHOD):
    prices = panel["prices"]
    funding = dict(panel["funding"])
    funding_dates = sorted(funding)
    by_price, by_pair = defaultdict(list), defaultdict(list)
    actuals, history = [], []
    pending = state = forecast = None
    for i in range(20, len(prices)):
        day, level = prices[i]
        if pending:
            previous_level, price_sign, state, forecast = pending
            outcome = int(level > previous_level)
            if forecast is not None:
                history.append((*forecast, outcome, day))
            actuals.append(outcome)
            by_price[price_sign].append(outcome)
            if state is not None:
                by_pair[price_sign, state[0]].append(outcome)
        sign = int(level > prices[i - 20][1])
        state = cash_state(day, funding, funding_dates, method_version=method_version)
        forecast = None
        if len(actuals) >= 60 and state is not None:
            base = (sum(actuals) + 1) / (len(actuals) + 2)
            same = by_price[sign]
            old = (sum(same) + 20 * base) / (len(same) + 20)
            subset = by_pair[sign, state[0]]
            if len(subset) >= 12:
                new = (sum(subset) + 40 * old) / (len(subset) + 40)
                forecast = (new, old, base)
        pending = (level, sign, state, forecast)

    def brier(col):
        return mean((x[col] - x[3]) ** 2 for x in history) if history else None

    def hit(col):
        return 100 * mean((x[col] >= 0.5) == x[3] for x in history) if history else None

    return {
        "as_of": prices[-1][0] if prices else None,
        "index": panel["index"],
        "funding_name": panel["name"],
        "unit": panel["unit"],
        "context": panel["context"],
        "source": panel["source"],
        "price_source": panel["price_source"],
        "value": funding[funding_dates[-1]] if funding_dates else None,
        "value_date": funding_dates[-1] if funding_dates else None,
        "signal_date": state[1] if state else None,
        "signal_change": state[2] if state else None,
        "current": forecast,
        "samples": len(history),
        "first_outcome": history[0][4] if history else None,
        "last_outcome": history[-1][4] if history else None,
        "brier": brier(0),
        "price_brier": brier(1),
        "base_brier": brier(2),
        "hit_pct": hit(0),
        "price_hit_pct": hit(1),
        "base_hit_pct": hit(2),
        "issue": panel.get("issue"),
    }


def from_inputs(inputs, digest, *, method_version=METHOD):
    if method_version not in (LEGACY_METHOD, METHOD):
        raise ValueError(f"不支持的资金试验版本: {method_version}")
    return {
        "version": 1,
        "method_version": method_version,
        "input_sha256": digest,
        "captured_at": inputs["captured_at"],
        "edition_id": inputs["edition_id"],
        "rows": {
            k: score(v, method_version=method_version)
            for k, v in inputs["markets"].items()
        },
    }


def read_raw(root, report=None):
    report = report or json.loads((root / REPORT).read_bytes())
    digest = report["input_sha256"]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("资金研究摘要无效")
    raw = (root / ARCHIVE / (digest + ".json")).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("资金资料摘要不符")
    return report, json.loads(raw)


def current_equity(root):
    equity = json.loads((root / markets.OBSERVATIONS).read_bytes())
    state = json.loads((root / markets.STATE).read_bytes())
    if any(equity[field] != state[field] for field in ("edition_id", "as_of_cst")):
        raise ValueError("资金试验的市场行情与本期权益截点不同")
    return equity


def _replay_matches(expected, actual, *, abs_tol=1e-12):
    """Compare replayed payloads strictly while tolerating 1-ULP cross-Python float rounding."""
    if type(expected) is not type(actual):
        if isinstance(expected, (int, float)) and not isinstance(expected, bool) and isinstance(actual, (int, float)) and not isinstance(actual, bool):
            return isclose(float(expected), float(actual), rel_tol=0.0, abs_tol=abs_tol)
        return False
    if isinstance(expected, float):
        return isclose(expected, actual, rel_tol=0.0, abs_tol=abs_tol)
    if isinstance(expected, dict):
        return expected.keys() == actual.keys() and all(
            _replay_matches(expected[k], actual[k], abs_tol=abs_tol) for k in expected
        )
    if isinstance(expected, (list, tuple)):
        return len(expected) == len(actual) and all(
            _replay_matches(a, b, abs_tol=abs_tol) for a, b in zip(expected, actual)
        )
    return expected == actual


def check(root=ROOT):
    with state_read_lock(root):
        report, inputs = read_raw(root)
        equity = current_equity(root)
        if inputs["edition_id"] != equity["edition_id"] or any(
            inputs["markets"][market]["prices"] != panel["benchmark"]["series"]
            for market, panel in equity["markets"].items()
        ):
            raise ValueError("资金试验的期号或基准行情已过时")
    version = report.get("method_version", METHOD)
    replayed = json.loads(encode(from_inputs(inputs, report["input_sha256"], method_version=version)))
    saved = json.loads(encode(report))
    if not _replay_matches(replayed, saved):
        raise ValueError("资金检验未复现")
    return report


def refresh(root=ROOT):
    with state_read_lock(root):
        equity = current_equity(root)
        debt = credit.read_packet(root / credit.DIR)
    markets.verify_snapshot(equity)
    manifest, bodies = rates._bundle(root)
    levels, _, links = rates.read_sources(manifest, bodies, include_dates=True)
    chinese = credit.spread_series(
        credit.curve_bundle(debt["sources"]), "notes", credit.TENORS.index("3年")
    )
    common = levels.get("us_2Y", {}).keys() & levels.get("us_10Y", {}).keys()
    us = {d: round(100 * (levels["us_10Y"][d] - levels["us_2Y"][d]), 4) for d in common}
    issue = ""
    hk_proof = {}
    try:
        raw = research_http.read(
            Request(HKMA, headers={"User-Agent": "Mozilla/5.0"}), timeout=15
        )
        hk = hk_series(raw)
        hk_proof = {"response_sha256": sha256(raw).hexdigest()}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        hk = {}
        issue = type(exc).__name__
        if (root / REPORT).exists():
            with state_read_lock(root):
                _, previous = read_raw(root)
            hk_old = previous["markets"]["hk_stock"]
            hk = dict(hk_old["funding"])
            hk_proof = {
                "retained_from": hk_old.get("retained_from", previous["captured_at"])
            }
    histories = {
        "a_share": (
            chinese,
            debt["sources"].get("history", {}).get("url", credit.CURRENT),
        ),
        "hk_stock": (hk, HKMA),
        "us_stock": (
            us,
            links["us_10Y"][max(us)][0]
            if us
            else "https://home.treasury.gov/resource-center/data-chart-center/interest-rates",
        ),
    }
    panels = {}
    for market, (series, source) in histories.items():
        bench = equity["markets"][market]["benchmark"]
        prices = bench["series"]
        data = [[d, series[d]] for d in sorted(series) if prices and d <= prices[-1][0]]
        name, unit, context = SOURCES[market]
        panels[market] = {
            "name": name,
            "unit": unit,
            "context": context,
            "prices": prices,
            "index": bench["name"],
            "funding": data,
            "source": source,
            "price_source": bench["source_url"],
        }
        if market == "hk_stock":
            panels[market].update(hk_proof, issue=issue)
    inputs = {
        "edition_id": equity["edition_id"],
        "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "markets": panels,
    }
    raw = encode(inputs)
    digest = sha256(raw).hexdigest()
    report = from_inputs(inputs, digest)
    with state_write_lock(root):
        if current_equity(root) != equity:
            raise ValueError("取数期间市场观察已更新，请按最新截点重算")
        if (root / REPORT).exists() and json.loads((root / REPORT).read_bytes())[
            "captured_at"
        ] > inputs["captured_at"]:
            raise ValueError("已有较新的收件")
        install_locked(
            root,
            [
                (root / ARCHIVE / (digest + ".json"), raw),
                (root / REPORT, encode(report)),
            ],
        )
    return report


def trial_series(root, report):
    _, inputs = read_raw(root, report)
    for market, row in report["rows"].items():
        prices = inputs["markets"][market]["prices"]
        yield {
            "market": market.replace("_", "-"),
            "key": "funding:" + market,
            "name": row["index"],
            "basis": row["index"] + "本币收盘",
            "calendar": [d for d, _ in prices],
            "series": [[d, v, None] for d, v in prices],
        }


def trial_rows(root, report):
    for observed in trial_series(root, report):
        row = report["rows"][observed["market"].replace("-", "_")]
        if not row["current"] or row["issue"]:
            continue
        new, old, base = row["current"]
        yield {
            **observed,
            "origin": row["as_of"],
            "horizon": 1,
            "target": "absolute",
            "probability": new,
            "legacy_probability": old,
            "baseline_probability": base,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "check"))
    args = parser.parse_args()
    result = (refresh if args.action == "refresh" else check)()
    for market, row in result["rows"].items():
        print(
            market, row["samples"], row["brier"], row["price_brier"], row["base_brier"]
        )

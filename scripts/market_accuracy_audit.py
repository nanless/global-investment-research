"""Replay directional market and sector forecasts from archived, dated closing observations."""

from __future__ import annotations

import argparse
import csv
import io
import hashlib
import json
import math
import re
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

if __package__:
    from . import a_share_industries as sw
    from . import market_observations as observations
    from .forecast_research_backtest import clean_rows
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import a_share_industries as sw
    import market_observations as observations
    from forecast_research_backtest import clean_rows
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
REPORT = Path("equity/state/market_accuracy_audit.json")
INPUTS = Path("equity/state/market_accuracy_audit_inputs")
QUOTES = Path("equity/state/market_accuracy_audit_quotes.json")
HORIZONS = (1, 5, 20)
LOOKBACK = 20
WARMUP = 60
MIN_CONDITION = 15
# Preserve the issuer notice used to normalize these sealed vintages if live split rules grow.
US_REPLAY_SPLIT_NOTICE = {
    "source_url": observations.SPLIT_SOURCE,
    "by_symbol": {code: {"2025-12-05": 2} for code in ("XLB", "XLE", "XLK", "XLU", "XLY")},
}
ANCHORS = {
    "a_share": (("sse_200w", "上证指数"), ("csi300_200w", "沪深300")),
    "hk_stock": (("hsi_200d", "恒生指数"),),
    "us_stock": (("sp500_200d", "标普500"),),
}
METHOD_URLS = {
    "rolling_origin": "https://otexts.com/fpp3/tscv.html",
    "paired_accuracy": "https://www.nber.org/papers/t0169",
    "binary_score": "https://journals.ametsoc.org/view/journals/mwre/78/1/1520-0493_1950_078_0001_vofeit_2_0_co_2.xml",
    "multiple_testing": "https://stat.ethz.ch/R-manual/R-devel/library/stats/html/p.adjust.html",
    "factor_selection": "https://www.nber.org/papers/w20592",
}


def encoded(obj):
    return (
        json.dumps(
            obj,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        + b"\n"
    )


def digest(data):
    return hashlib.sha256(data).hexdigest()


def compact_series(raw, name, group):
    return {k: raw[k] for k in ("code", "series", "source_url")} | {
        "name": name,
        "group": group,
    }


def price_panel(snapshot, market, anchors):
    panel = snapshot["markets"][market]
    base = compact_series(panel["benchmark"], panel["benchmark"]["name"], "benchmark")
    calendar = {d for d, _ in base["series"]}
    start, end = min(calendar), max(calendar)
    series = []
    for field, name in anchors:
        item = compact_series(snapshot["moving_averages"][field], name, "market_index")
        item["series"] = [row for row in item["series"] if start <= row[0] <= end]
        calendar.update(row[0] for row in item["series"])
        series.append(item)
    series.extend(compact_series(item, item["name"], "broad_sector") for item in panel["sectors"])
    return {"basis": panel["basis"], "calendar": sorted(calendar), "benchmark": base, "series": series}


def prepare_inputs(root, cutoff, *, prefer_current_edition=False):
    """Collect only research vintages actually received by cutoff, preserving separate market dates."""
    if cutoff.utcoffset() is None:
        raise ValueError("采集截点必须带时区")
    with state_read_lock(root):
        snap = None
        if prefer_current_edition:
            state_path = root / "equity/state/market_state.json"
            obs_path = root / observations.OBSERVATIONS
            if state_path.is_file() and obs_path.is_file():
                state = json.loads(state_path.read_bytes())
                candidate = json.loads(obs_path.read_bytes())
                if (
                    candidate.get("edition_id") == state.get("edition_id")
                    and candidate.get("as_of_cst") == state.get("as_of_cst")
                    and datetime.fromisoformat(candidate["retrieved_at"]) <= cutoff
                    and datetime.fromisoformat(candidate["as_of_cst"]) <= cutoff
                ):
                    snap = candidate
        if snap is None:
            snap = observations.load_vintage(
                root, cutoff.isoformat(), include_observations=True
            )
        sw_raw = (root / sw.FILE).read_bytes()
    observations.verify_snapshot(snap)
    store = json.loads(sw_raw)
    sw.validate(store)
    through = snap["markets"]["a_share"]["observation_date"]
    days = sw.materialize(store, known_at=cutoff, through=through)
    sw_calendar = sw.trading_dates(store, known_at=cutoff, through=through)
    if not sw_calendar:
        raise ValueError("截点前未取得可独立核对的申万交易日清单")
    inputs = {
        "version": 1,
        "observation_cutoff": snap["as_of_cst"],
        "market_retrieved_at": snap["retrieved_at"],
        "split_actions": snap["split_actions"],
        "markets": {},
    }
    vintages = [
        v
        for v in store["vintages"]
        if datetime.fromisoformat(v["retrieved_at"]) <= cutoff
    ]
    inputs["shenwan_retrieved_at"] = vintages[-1]["retrieved_at"]
    for market, anchors in ANCHORS.items():
        panel = price_panel(snap, market, anchors)
        if market == "a_share":
            start, end = panel["benchmark"]["series"][0][0], panel["benchmark"]["series"][-1][0]
            panel["calendar"] = sorted(set(panel["calendar"]) | {d for d in sw_calendar if start <= d <= end})
            for code, name in store["industries"].items():
                values = [
                    [d, days[d][code][0]] for d in sorted(days) if start <= d <= end
                ]
                panel["series"].append(
                    {
                        "group": "shenwan",
                        "code": code,
                        "name": name,
                        "source_url": store["source_url"],
                        "series": values,
                    }
                )
        inputs["markets"][market] = panel
    return inputs


def positive_return(value):
    # Count numerical equality to the precision of a return as non-positive.
    return value > 1e-12


def returns(closes, benchmark, left, right):
    change = closes[right] / closes[left] - 1.0
    if benchmark is not None:
        change -= benchmark[right] / benchmark[left] - 1.0
    return change


def origins(dates, closes, benchmark, horizon):
    """Features and matured labels use an expanding window; the test grid is independent of future labels."""
    if horizon not in HORIZONS:
        raise ValueError("期限须为 1、5 或 20 个交易日")
    missing = [0]
    for i, close in enumerate(closes):
        missing.append(
            missing[-1]
            + int(close is None or (benchmark is not None and benchmark[i] is None))
        )
    wins = [0, 0]
    counts = [0, 0]
    # Keep the training trial's feature at its actual origin. Read its label at maturity.
    pending = deque()
    rows = []
    first_ready = LOOKBACK + WARMUP + horizon - 1
    incomplete = 0
    for i in range(LOOKBACK, len(dates)):
        while pending and pending[0][0] == i:
            _, signal, old_i = pending.popleft()
            if missing[i + 1] == missing[old_i]:
                wins[signal] += positive_return(returns(closes, benchmark, old_i, i))
                counts[signal] += 1
        on_grid = (
            i >= first_ready
            and (i - first_ready) % horizon == 0
            and i + horizon < len(dates)
        )
        if missing[i + 1] != missing[i - LOOKBACK]:
            incomplete += int(on_grid)
            continue
        signal = int(positive_return(returns(closes, benchmark, i - LOOKBACK, i)))
        pending.append((i + horizon, signal, i))
        if not on_grid:
            continue
        if sum(counts) < WARMUP or missing[i + horizon + 1] != missing[i]:
            incomplete += 1
            continue
        baseline = (sum(wins) + 1) / (sum(counts) + 2)
        forecast = (
            (wins[signal] + 1) / (counts[signal] + 2)
            if counts[signal] >= MIN_CONDITION
            else baseline
        )
        realized = returns(closes, benchmark, i, i + horizon)
        rows.append(
            {
                "origin": dates[i],
                "end": dates[i + horizon],
                "n_training": sum(counts),
                "conditional_training": counts[signal],
                "positive_signal": bool(signal),
                "probability": forecast,
                "baseline_probability": baseline,
                "realized_pct": realized * 100,
                "positive": positive_return(realized),
                "flat": abs(realized) <= 1e-12,
            }
        )
    return rows, incomplete


def average(xs):
    return sum(xs) / len(xs) if xs else None


def percent(value):
    return None if value is None else round(100 * value, 4)


def _parse_binary_outcome(value):
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        if value == 0 or value == 0.0:
            return 0.0
        if value == 1 or value == 1.0:
            return 1.0
    raise ValueError(f"Binary outcome must be 0, 1, 0.0, 1.0, True, or False, got {value!r}")


def murphy_brier_decomposition(probs, outcomes, *, n_bins=5):
    """Exact Murphy (1973) 3-way Brier decomposition + calibration curve bins.

    For bin-averaged forecasts `f_k = mean(p_i for i in bin_k)` and observed frequencies
    `o_k = mean(y_i for i in bin_k)`, guarantees the exact algebraic identity to `< 1e-12`:

        brier_score == reliability - resolution + uncertainty

    Also reports `raw_brier_score = mean((p_i - y_i)^2)` and the Stephenson et al. (2008)
    exact `within_bin_term = raw_brier_score - brier_score`.
    """
    if type(n_bins) is not int or n_bins < 1:
        raise ValueError(f"n_bins must be a positive integer, got {n_bins!r}")
    p_list = [float(v) for v in probs]
    y_list = [_parse_binary_outcome(o) for o in outcomes]
    n = len(p_list)
    if n == 0 or n != len(y_list):
        raise ValueError("probs and outcomes must be equal-length non-empty sequences")
    if any(not math.isfinite(p) or p < 0.0 or p > 1.0 for p in p_list):
        raise ValueError("All forecast probabilities must be finite and in [0.0, 1.0]")

    base_rate = math.fsum(y_list) / n
    uncertainty = base_rate * (1.0 - base_rate)
    raw_brier = math.fsum((p - y) ** 2 for p, y in zip(p_list, y_list)) / n

    buckets = [[] for _ in range(n_bins)]
    for p, y in zip(p_list, y_list):
        idx = min(n_bins - 1, int(p * n_bins))
        buckets[idx].append((p, y))

    reliability = 0.0
    resolution = 0.0
    brier_binned = 0.0
    within_bin = 0.0
    bins_out = []
    calibration_curve = []

    for idx, bucket in enumerate(buckets):
        lo = idx / n_bins
        hi = (idx + 1) / n_bins
        nk = len(bucket)
        if nk == 0:
            bins_out.append(
                {
                    "bin_index": idx,
                    "lower": lo,
                    "upper": hi,
                    "count": 0,
                    "mean_forecast_prob": None,
                    "observed_freq": None,
                    "calibration_gap": None,
                }
            )
            continue
        fk = math.fsum(p for p, _ in bucket) / nk
        ok = math.fsum(y for _, y in bucket) / nk
        weight = nk / n
        reliability += weight * ((fk - ok) ** 2)
        resolution += weight * ((ok - base_rate) ** 2)
        brier_binned += math.fsum((fk - y) ** 2 for _, y in bucket) / n
        within_bin += (
            math.fsum((p - fk) ** 2 - 2.0 * (p - fk) * (y - ok) for p, y in bucket) / n
        )
        entry = {
            "bin_index": idx,
            "lower": lo,
            "upper": hi,
            "count": nk,
            "mean_forecast_prob": fk,
            "observed_freq": ok,
            "calibration_gap": fk - ok,
        }
        bins_out.append(entry)
        calibration_curve.append(entry)

    reconstructed = reliability - resolution + uncertainty
    identity_residual = abs(brier_binned - reconstructed)
    bss = (1.0 - brier_binned / uncertainty) if uncertainty > 1e-15 else 0.0
    raw_bss = (1.0 - raw_brier / uncertainty) if uncertainty > 1e-15 else 0.0

    return {
        "n": n,
        "n_bins": n_bins,
        "base_rate": base_rate,
        "brier_score": brier_binned,
        "raw_brier_score": raw_brier,
        "within_bin_term": within_bin,
        "reliability": reliability,
        "resolution": resolution,
        "uncertainty": uncertainty,
        "identity_residual": identity_residual,
        "brier_skill_score": bss,
        "raw_brier_skill_score": raw_bss,
        "bins": bins_out,
        "calibration_curve": calibration_curve,
    }


def hit_rate_payoff_matrix(outcomes, returns_pct):
    """Compute win rate, average win/loss, payoff ratio, expectancy, and Kelly fraction.

    `outcomes` is a sequence of boolean/binary indicators (`True`/`1` for wins, `False`/`0`
    for losses) aligned with `returns_pct` (realized return in percentage points).
    Guarantees exact algebraic identity:
        expectancy_pct == win_rate * avg_win_pct + (1 - win_rate) * avg_loss_pct
    """
    o_list = [_parse_binary_outcome(o) == 1.0 for o in outcomes]
    r_list = [float(r) for r in returns_pct]
    n = len(o_list)
    if n == 0 or n != len(r_list):
        raise ValueError("outcomes and returns_pct must be equal-length non-empty sequences")
    if any(not math.isfinite(r) for r in r_list):
        raise ValueError("All returns_pct values must be finite")

    win_rets = [r for o, r in zip(o_list, r_list) if o]
    loss_rets = [r for o, r in zip(o_list, r_list) if not o]
    n_wins = len(win_rets)
    n_losses = len(loss_rets)
    win_rate = n_wins / n
    loss_rate = n_losses / n

    avg_win = (math.fsum(win_rets) / n_wins) if n_wins > 0 else 0.0
    avg_loss = (math.fsum(loss_rets) / n_losses) if n_losses > 0 else 0.0
    avg_loss_abs = (math.fsum(abs(r) for r in loss_rets) / n_losses) if n_losses > 0 else 0.0
    payoff_ratio = (avg_win / avg_loss_abs) if avg_loss_abs > 1e-12 else None
    expectancy = win_rate * avg_win + loss_rate * avg_loss

    gross_win = math.fsum(r for r in win_rets if r > 0.0)
    gross_loss = math.fsum(abs(r) for r in loss_rets if r < 0.0)
    profit_factor = (gross_win / gross_loss) if gross_loss > 1e-12 else None
    kelly = (
        win_rate - (loss_rate / payoff_ratio)
        if (payoff_ratio is not None and payoff_ratio > 1e-12)
        else None
    )

    return {
        "n": n,
        "wins": n_wins,
        "losses": n_losses,
        "win_rate": win_rate,
        "win_rate_pct": win_rate * 100.0,
        "avg_win_pct": avg_win,
        "avg_loss_pct": avg_loss,
        "avg_loss_abs_pct": avg_loss_abs,
        "payoff_ratio": payoff_ratio,
        "expectancy_pct": expectancy,
        "profit_factor": profit_factor,
        "kelly_fraction": kelly,
    }


def collect_calibration_samples(inputs, *, horizon=1, target="absolute", groups=("market_index",)):
    """Replay out-of-sample forecast samples from verified frozen inputs for Murphy calibration."""
    collected = []
    group_set = set(groups)
    for market, panel in (inputs.get("markets") or {}).items():
        calendar = panel.get("calendar") or []
        if not calendar:
            continue
        bench = panel["benchmark"]
        bench_prices = dict(clean_rows(bench["series"], calendar[-1], 2, (1,)))
        for instrument in panel["series"]:
            if instrument["group"] not in group_set:
                continue
            series = instrument["series"]
            if not series:
                continue
            prices = dict(clean_rows(series, calendar[-1], 2, (1,)))
            dates = [d for d in calendar if prices and d >= series[0][0] and d <= series[-1][0]]
            levels = [prices.get(d) for d in dates]
            base_levels = [bench_prices.get(d) for d in dates]
            samples, _ = origins(dates, levels, base_levels if target == "excess" else None, horizon)
            collected.extend(samples)
    return collected


def hac_comparison(diffs):
    """Paired directional hit gains, with a Bartlett HAC covariance through four test origins."""
    n = len(diffs)
    if n < 40 or sum(x != 0 for x in diffs) < 10:
        return None, None
    center = sum(diffs) / n
    z = [x - center for x in diffs]
    long_var = math.fsum(v * v for v in z) / n
    for lag in range(1, 5):
        gamma = math.fsum(z[i] * z[i - lag] for i in range(lag, n)) / n
        long_var += 2 * (1 - lag / 5) * gamma
    if long_var <= 1e-12:
        return None, None
    se = math.sqrt(long_var / n)
    bounds = [
        percent(max(-1.0, center - 1.959964 * se)),
        percent(min(1.0, center + 1.959964 * se)),
    ]
    return bounds, round(math.erfc(abs(center) / (se * math.sqrt(2))), 12)


def score(samples):
    up = [sample["positive"] for sample in samples]
    p = [sample["probability"] for sample in samples]
    b = [sample["baseline_probability"] for sample in samples]
    hits = [int((prob > 0.5) == outcome) for prob, outcome in zip(p, up)]
    base_hits = [int((prob > 0.5) == outcome) for prob, outcome in zip(b, up)]
    gains = [a - base for a, base in zip(hits, base_hits)]
    n = len(up)
    n_up = sum(up)
    mid = n // 2
    interval, p_value = hac_comparison(gains)

    def loss(probs):
        return round(sum((v - y) ** 2 for v, y in zip(probs, up)) / n, 6) if n else None

    def balanced(probs):
        if not 0 < n_up < n:
            return None
        true_up = sum(v > 0.5 and y for v, y in zip(probs, up))
        true_other = sum(v <= 0.5 and not y for v, y in zip(probs, up))
        return percent((true_up / n_up + true_other / (n - n_up)) / 2)

    return {
        "n": n,
        "hits": sum(hits),
        "baseline_hits": sum(base_hits),
        "start": samples[0]["origin"] if n else None,
        "end": samples[-1]["end"] if n else None,
        "n_model_positive_calls": sum(v > 0.5 for v in p),
        "n_baseline_positive_calls": sum(v > 0.5 for v in b),
        "n_disagreements": sum(x != 0 for x in gains),
        "n_positive": n_up,
        "n_flat": sum(s["flat"] for s in samples),
        "hit_rate_pct": percent(average(hits)),
        "baseline_hit_rate_pct": percent(average(base_hits)),
        "always_positive_hit_pct": percent(average(up)),
        "advantage_pp": percent(average(gains)),
        "balanced_accuracy_pct": balanced(p),
        "baseline_balanced_accuracy_pct": balanced(b),
        "brier": loss(p),
        "baseline_brier": loss(b),
        "first_half_advantage_pp": percent(average(gains[:mid])),
        "second_half_advantage_pp": percent(average(gains[mid:])),
        "interval_pp": interval,
        "raw_p": p_value,
    }


def apply_holm(rows):
    """Include untestable hypotheses in the family as p=1, retaining their missing estimates in the report."""
    tested = sorted(
        (r for r in rows if r["raw_p"] is not None), key=lambda row: row["raw_p"]
    )
    maximum = 0.0
    for i, row in enumerate(tested):
        maximum = max(maximum, min(1.0, (len(rows) - i) * row["raw_p"]))
        row["holm_p"] = round(maximum, 10)
    for row in rows:
        row.setdefault("holm_p", None)
        if row["holm_p"] is None:
            row["evidence"] = "样本或可区分的判断不足"
        elif (
            row["holm_p"] < 0.05
            and row["advantage_pp"] > 0
            and row["first_half_advantage_pp"] > 0
            and row["second_half_advantage_pp"] > 0
            and row["brier"] < row["baseline_brier"]
        ):
            row["evidence"] = "历史样本内通过校正，待事前复验"
        else:
            row["evidence"] = "尚无稳定方向优势证据"


def study(inputs, requested=None):
    rows = []
    for market, panel in inputs["markets"].items():
        calendar = panel["calendar"]
        if calendar != sorted(set(calendar)) or any(
            date.fromisoformat(d).isoformat() != d for d in calendar
        ):
            raise ValueError("交易日历未排序或含重复日期")
        dateset = set(calendar)
        bench = panel["benchmark"]
        bench_prices = dict(clean_rows(bench["series"], calendar[-1], 2, (1,)))
        for instrument in panel["series"]:
            group, code = instrument["group"], instrument["code"]
            if requested and requested[:2] != (market, code):
                continue
            series = instrument["series"]
            prices = dict(clean_rows(series, calendar[-1], 2, (1,)))
            if not set(prices).issubset(dateset):
                raise ValueError(f"{code} 存在交易日历外的观测")
            dates = [
                d
                for d in calendar
                if prices and d >= series[0][0] and d <= series[-1][0]
            ]
            levels = [prices.get(d) for d in dates]
            base_levels = [bench_prices.get(d) for d in dates]
            for target in (
                ("absolute",) if group == "market_index" else ("absolute", "excess")
            ):
                for horizon in HORIZONS:
                    if requested and requested[2:] != (target, horizon):
                        continue
                    samples, skipped = origins(
                        dates,
                        levels,
                        base_levels if target == "excess" else None,
                        horizon,
                    )
                    if requested:
                        return samples
                    rows.append(
                        {
                            "market": market,
                            "group": group,
                            "code": code,
                            "name": instrument["name"],
                            "target": target,
                            "horizon": horizon,
                            "skipped": skipped,
                            "benchmark_name": bench["name"],
                            "source_url": instrument["source_url"],
                            "first_price": dates[0] if dates else None,
                            "last_price": dates[-1] if dates else None,
                            "missing_trading_dates": [
                                d for d in dates if d not in prices
                            ],
                            **score(samples),
                        }
                    )
    if requested:
        raise ValueError("没有此市场、指数、行业或期限的组合")
    apply_holm(rows)
    return rows


def replay_frozen_hk(root, cutoff):
    """Recompute the Hong Kong price-only direction model from a real sealed edition."""
    if cutoff.utcoffset() is None:
        raise ValueError("历史截点必须带时区")
    if __package__:
        from . import freeze_research_inputs
        from .providers import hk_cash_calendar
    else:
        import freeze_research_inputs
        from providers import hk_cash_calendar

    evidence = freeze_research_inputs.replay_edition_observations(root, cutoff)
    snapshot = evidence.pop("snapshot")
    market = "hk_stock"
    anchors = (*ANCHORS[market], ("hstech_200d", "恒生科技指数"))
    panel = price_panel(snapshot, market, anchors)
    benchmark_dates = [day for day, _ in panel["benchmark"]["series"]]
    sessions, calendar_evidence = hk_cash_calendar.completed_sessions(
        benchmark_dates[0], benchmark_dates[-1], snapshot["as_of_cst"]
    )
    date_set = set(sessions)
    for item in [panel["benchmark"], *panel["series"]]:
        code = item["code"]
        if not item["series"] or item["source_url"] != observations.source_url(market, code, "", ""):
            raise ValueError(f"{code} 缺少对应的恒生指数行情原件")
        for day, _ in item["series"]:
            if day not in date_set:
                raise ValueError(f"{code} {day} 未到港股终盘或无交易")
    if benchmark_dates != sessions:
        missing = sorted(date_set - set(benchmark_dates))
        raise ValueError("恒生综合基准缺少日历内收盘 " + ", ".join(missing))
    inputs = {"markets": {market: panel}}
    return {
        "scope": "港股价格方向历史复算，含恒指、恒生科技与12个恒生综合行业",
        "method": "按20日价格信号，逐步纳入已到期标签，统计1/5/20日绝对及相对方向误差",
        "limits": "港股单独比较，未包含个股财务、ETF净值、宏观因子或当时实际首发预测",
        "requested_cutoff": cutoff.isoformat(),
        "frozen_evidence": evidence,
        "market_retrieved_at": snapshot["retrieved_at"],
        "market_observation_cutoff": snapshot["as_of_cst"],
        "market_observation_date": snapshot["markets"][market]["observation_date"],
        "benchmark": {key: panel["benchmark"][key] for key in ("code", "name", "source_url")},
        "benchmark_sessions_checked": len(sessions),
        "calendar_evidence": calendar_evidence,
        "inputs_sha256": digest(encoded(inputs)),
        "rows": study(inputs),
    }


def replay_frozen_us(root, cutoff):
    """Replay actual sealed issuer NAVs and a separately dated secondary index quote."""
    if cutoff.utcoffset() is None:
        raise ValueError("历史截点必须带时区")
    if __package__:
        from . import freeze_research_inputs
        from .providers import us_cash_calendar
    else:
        import freeze_research_inputs
        from providers import us_cash_calendar

    evidence = freeze_research_inputs.replay_edition_observations(root, cutoff)
    snapshot = evidence.pop("snapshot")
    market = "us_stock"
    panel = price_panel(snapshot, market, ())
    navs = [panel["benchmark"], *panel["series"]]
    for item in navs:
        code = item["code"]
        if not item["series"] or item["source_url"] != observations.source_url(market, code, "", ""):
            raise ValueError(f"{code} 缺少相符的道富基金净值原件")

    spx = compact_series(snapshot["moving_averages"]["sp500_200d"], "标普500指数", "market_index")
    spx_url = re.search(r",day,(\d{4}-\d{2}-\d{2}),(\d{4}-\d{2}-\d{2}),", spx["source_url"])
    if (not spx_url or not spx["series"]
            or spx["source_url"] != observations.source_url(market, "SPX", *spx_url.groups())
            or spx["series"][0][0] < spx_url[1] or spx["series"][-1][0] > spx_url[2]):
        raise ValueError("SPX 缺少相符的指数分发行情")
    # NAV horizons are confined to each fund's own dated window in study().
    # Keep the independent index close even when the issuer's NAV lags it.
    instruments = [*navs, spx]
    date_lists = {item["code"]: [d for d, _ in item["series"]] for item in instruments}
    sessions, calendar_evidence = us_cash_calendar.completed_sessions(
        min(dates[0] for dates in date_lists.values()),
        max(dates[-1] for dates in date_lists.values()),
        snapshot["as_of_cst"],
    )
    expected = set(sessions)
    for code, dates in date_lists.items():
        invalid = sorted(set(dates) - expected)
        if invalid:
            raise ValueError(f"{code} {invalid[0]} 未到美股现金收盘或无交易")
        missing = sorted({d for d in sessions if dates[0] <= d <= dates[-1]} - set(dates))
        if missing:
            raise ValueError(f"{code} 缺少已知交易日 {missing[0]}")
    basis = snapshot["split_actions"]
    if basis != US_REPLAY_SPLIT_NOTICE:
        raise ValueError("封存基金的份额拆分口径与发行商公告不符")

    panel["series"].insert(0, spx)
    panel["calendar"] = sessions
    inputs = {"markets": {market: panel}, "split_actions": basis, "calendar_evidence": calendar_evidence}
    rows = study(inputs)
    for row in rows:
        if row["group"] == "market_index":
            row["price_basis"] = "标普500指数价格，腾讯分发"
            row["benchmark_name"] = None
        else:
            row["price_basis"] = panel["basis"]
    benchmark = panel["benchmark"]
    return {
        "scope": "道富11只行业ETF净值方向与分列的标普500指数方向复算",
        "method": "按20日价格信号，逐步纳入已到期标签，统计1/5/20日方向误差。行业相对收益以SPY净值为尺。",
        "limits": "采用当期封存的整理后序列。保留发行商单位净值口径，现金分配未再投资。原始工作簿、实际首发预测与完整因果估值另需留档。",
        "requested_cutoff": cutoff.isoformat(),
        "frozen_evidence": evidence,
        "market_retrieved_at": snapshot["retrieved_at"],
        "market_observation_cutoff": snapshot["as_of_cst"],
        "nav_observation_date": date_lists["SPY"][-1],
        "index_observation_date": date_lists["SPX"][-1],
        "benchmark": {key: benchmark[key] for key in ("code", "name", "source_url")},
        "benchmark_sessions_checked": len(date_lists["SPY"]),
        "index_sessions_checked": len(date_lists["SPX"]),
        "calendar_evidence": calendar_evidence,
        "split_actions": basis,
        "inputs_sha256": digest(encoded(inputs)),
        "rows": rows,
    }


def report_for(inputs, fingerprint):
    rows = study(inputs)
    return {
        "version": 1,
        "study_type": "以已采集的历史价格事后重建，未登记为当时实际预测",
        "input_sha256": fingerprint,
        "observation_cutoff": inputs["observation_cutoff"],
        "market_retrieved_at": inputs["market_retrieved_at"],
        "shenwan_retrieved_at": inputs["shenwan_retrieved_at"],
        "method_sources": METHOD_URLS,
        "method": "按标的过去20个交易日正/非正分组，使用该组在预测时已到期的历史标签估计上涨概率。相对收益为同币种标的涨幅减当地宽基涨幅；对应信号也用相对涨幅。条件组少于15个标签时退回全样本概率，双方均加一平滑。平盘归入非正类，概率恰好50%判非正。基准使用完全相同的已到期标签。累计至少60个已到期标签后按固定网格测试1、5、20个交易日，测试窗互不重叠；训练标签可重叠。",
        "limits": "属探索性比较。输入按当时经济观察日重建，今天取得的修订历史与收盘时即时可得数据可能不同。美国行业基金净值已调整拆股、未计现金分配再投资。价格及相对指标均未扣交易成本。各市场样本期不同。三市宽行业和申万一级是不同分类，行业样本同日高度相关。比较采用日期配对、滞后4个测试时点的Bartlett协方差近似及双侧检验。少于40个测试或判断不同少于10次时不估计区间和概率。对全部指标/目标/期限共同作Holm校正。区间为逐行95%近似区间，未作同时区间调整；研究选题与方法仍需新的事前样本验证。",
        "family_size": len(rows),
        "rows": rows,
    }


def input_path(hash_value):
    if not isinstance(hash_value, str) or not re.fullmatch(r"[a-f0-9]{64}", hash_value):
        raise ValueError("冻结输入摘要格式无效")
    return INPUTS / (hash_value + ".json")


def refresh(root=ROOT, cutoff=None):
    root = root.resolve()
    prefer_current = cutoff is None
    cutoff = cutoff or datetime.now(timezone.utc)
    inputs = prepare_inputs(root, cutoff, prefer_current_edition=prefer_current)
    raw = encoded(inputs)
    key = digest(raw)
    result = report_for(inputs, key)
    with state_write_lock(root):
        dest = root / input_path(key)
        existing = (
            json.loads((root / REPORT).read_bytes())
            if (root / REPORT).exists()
            else None
        )
        if existing:
            for field in (
                "market_retrieved_at",
                "shenwan_retrieved_at",
                "observation_cutoff",
            ):
                if datetime.fromisoformat(result[field]) < datetime.fromisoformat(
                    existing[field]
                ):
                    raise ValueError("较早的采集版本不能覆盖新报告")
        if dest.exists() and dest.read_bytes() != raw:
            raise ValueError("已有冻结输入与内容摘要冲突")
        writes = [] if dest.exists() else [(dest, raw)]
        new = encoded(result)
        if not (root / REPORT).exists() or (root / REPORT).read_bytes() != new:
            writes.append((root / REPORT, new))
        install_locked(root, writes)
    return result


def read_inputs(root, saved):
    key = saved["input_sha256"]
    raw = (root / input_path(key)).read_bytes()
    if digest(raw) != key:
        raise ValueError("冻结行情与报告的摘要不同")
    return json.loads(raw)


def verify_saved_audit(root=ROOT):
    root = Path(root).resolve()
    with state_read_lock(root):
        saved = json.loads((root / REPORT).read_bytes())
        inputs = read_inputs(root, saved)
    rebuilt = report_for(inputs, saved["input_sha256"])
    if saved != rebuilt:
        raise ValueError("方向检验结果与冻结行情的复算不一致")
    return saved


def compare_levels(market, item, expected, levels, url, error=None):
    source = dict(levels)
    paired = [
        {"date": day, "saved_close": close, "source_close": source.get(day)}
        for day, close in expected
    ]
    complete = len(paired) == 2 and all(r["source_close"] is not None for r in paired)
    match = complete and all(
        math.isclose(r["source_close"], r["saved_close"], abs_tol=1e-8, rel_tol=1e-12)
        for r in paired
    )
    return {
        "market": market,
        "group": item["group"],
        "code": item["code"],
        "name": item["name"],
        "source_url": url,
        "checked": paired,
        "status": "match" if match else "revised" if complete else "missing",
        "detail": error,
    }


def index_route_url(market, code, first, last):
    if market == "us_stock":
        return "https://cdn.cboe.com/api/global/us_indices/daily_prices/SPX_History.csv"
    route, symbol = (
        ("hkfqkline", "hkHSI") if market == "hk_stock" else ("newfqkline", "sh" + code)
    )
    return f"https://web.ifzq.gtimg.cn/appstock/app/{route}/get?param={symbol},day,{first},{last},640,qfq"


def index_comparison(market, item, calendar, values, error=None):
    expected = item["series"]
    code = item["code"]
    first, last = expected[0][0], expected[-1][0]
    url = index_route_url(market, code, first, last)
    result = {
        "market": market,
        "name": item["name"],
        "code": code,
        "source_url": url,
        "expected_sessions": len(expected),
        "first_session": first,
        "last_session": last,
        "observations": [],
        "status": "missing",
    }
    if error is not None:
        return {**result, "detail": error}
    source_dates = {d for d in values if first <= d <= last}
    result["source_closes"] = [[d, values[d]] for d in sorted(source_dates)]
    prices = dict(expected)
    result["missing_sessions"] = sorted(prices.keys() - source_dates)
    result["extra_sessions"] = sorted(source_dates - prices.keys())
    common = sorted(prices.keys() & source_dates)
    pairs = [
        {"date": d, "saved_close": prices[d], "source_close": values[d]} for d in common
    ]
    result["observations"] = pairs[-2:]
    result["matches_at_two_decimals"] = sum(
        round(r["source_close"], 2) == round(r["saved_close"], 2) for r in pairs
    )
    result["differences_at_two_decimals"] = [
        r for r in pairs if round(r["source_close"], 2) != round(r["saved_close"], 2)
    ]
    result["max_abs_difference_points"] = round(
        max((abs(v["saved_close"] - v["source_close"]) for v in pairs), default=0.0),
        6,
    )
    if result["missing_sessions"] or result["extra_sessions"]:
        result["status"] = "calendar_difference"
    else:
        dates = [d for d in calendar if first <= d <= last]
        original = [prices.get(d) for d in dates]
        second = [round(values[d], 2) if d in values else None for d in dates]
        changed, sample_count = 0, 0
        for h in HORIZONS:
            a, _ = origins(dates, original, None, h)
            b, _ = origins(dates, second, None, h)
            sample_count += len(a)
            if len(a) != len(b):
                raise ValueError("第二行情路径产生不同测试窗口")
            for old, new in zip(a, b):
                changed += any(
                    old[k] != new[k]
                    for k in (
                        "origin",
                        "end",
                        "positive",
                        "positive_signal",
                        "probability",
                        "baseline_probability",
                    )
                )
        result["replayed_origins"] = sample_count
        result["changed_origin_outcomes_or_predictions"] = changed
        result["status"] = (
            "direction_difference"
            if changed
            else (
                "level_difference_only"
                if result["differences_at_two_decimals"]
                else "match"
            )
        )
    return result


def second_index_route(market, item, calendar):
    expected = item["series"]
    symbol = "hkHSI" if market == "hk_stock" else "sh" + item["code"]
    url = index_route_url(market, item["code"], expected[0][0], expected[-1][0])
    try:
        with urlopen(
            Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20
        ) as response:
            if market == "us_stock":
                rows = csv.DictReader(io.StringIO(response.read().decode("utf-8-sig")))
                calendar_set = set(calendar)
                values = {}
                for r in rows:
                    if r["SPX"] not in ("", "."):
                        day = datetime.strptime(r["DATE"], "%m/%d/%Y").date()
                        iso = day.isoformat()
                        if day.weekday() >= 5 and iso not in calendar_set:
                            continue
                        values[iso] = float(r["SPX"])
            else:
                bundle = json.load(response)["data"][symbol]
                values = {
                    r[0]: float(r[2]) for r in (bundle.get("qfqday") or bundle["day"])
                }
        return index_comparison(market, item, calendar, values)
    except (OSError, ValueError, KeyError, IndexError) as exc:
        return index_comparison(market, item, calendar, {}, str(exc))


def source_check(root=ROOT):
    """Re-request the same two dated closes used for the terminal daily changes, plus a second SPX route."""
    root = Path(root).resolve()
    with state_read_lock(root):
        saved = json.loads((root / REPORT).read_bytes())
        inputs = read_inputs(root, saved)
    queries = []
    shenwan = []
    for market, panel in inputs["markets"].items():
        for item in [panel["benchmark"], *panel["series"]]:
            dest = shenwan if item["group"] == "shenwan" else queries
            dest.append((market, item))

    def fetch_one(query):
        market, item = query
        expected = item["series"][-2:]
        url = item["source_url"]
        try:
            raw = observations.fetch_series(
                market, item["code"], expected[0][0], expected[-1][0]
            )
            return compare_levels(
                market, item, expected, raw["series"], raw["source_url"]
            )
        except (OSError, ValueError, KeyError, IndexError) as exc:
            return compare_levels(market, item, expected, [], url, str(exc))

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(fetch_one, queries))
    dates = sorted({d for _, item in shenwan for d, _ in item["series"][-2:]})
    sw_error = None
    try:
        _, sw_rows, _, _ = sw.fetch(
            date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
        )
    except (OSError, ValueError, KeyError, IndexError) as exc:
        sw_rows, sw_error = {}, str(exc)
    for market, item in shenwan:
        expected = item["series"][-2:]
        fresh = [
            [d, r[item["code"]][0]] for d, r in sw_rows.items() if item["code"] in r
        ]
        results.append(
            compare_levels(market, item, expected, fresh, sw.SOURCE, sw_error)
        )
    indexes = [
        (market, item) for market, item in queries if item["group"] == "market_index"
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        second = list(
            pool.map(
                lambda pair: second_index_route(
                    *pair, inputs["markets"][pair[0]]["calendar"]
                ),
                indexes,
            )
        )
    receipt = {
        "version": 1,
        "input_sha256": saved["input_sha256"],
        "rows": results,
        "index_second_sources": second,
    }
    receipt["checked_at"] = datetime.now(timezone.utc).isoformat()
    with state_write_lock(root):
        pointer = json.loads((root / REPORT).read_bytes())
        if pointer["input_sha256"] != saved["input_sha256"]:
            raise ValueError("重取期间行情研究已刷新，请重新核对")
        install_locked(root, [(root / QUOTES, encoded(receipt))])
    return receipt


def verify_saved_quotes(root=ROOT):
    root = Path(root).resolve()
    with state_read_lock(root):
        saved = json.loads((root / REPORT).read_bytes())
        inputs = read_inputs(root, saved)
        receipt = json.loads((root / QUOTES).read_bytes())
    if receipt["input_sha256"] != saved["input_sha256"]:
        raise ValueError("价格重取的输入版本与方向报告不同")
    checked_at = datetime.fromisoformat(receipt["checked_at"])
    if checked_at.utcoffset() is None or any(
        checked_at < datetime.fromisoformat(inputs[field])
        for field in ("market_retrieved_at", "shenwan_retrieved_at")
    ):
        raise ValueError("重取时间早于原始采集")
    registry = {
        (market, item["code"]): item
        for market, panel in inputs["markets"].items()
        for item in [panel["benchmark"], *panel["series"]]
    }

    def keys(rows):
        return [(row["market"], row["code"]) for row in rows]

    rows = receipt["rows"]
    if sorted(keys(rows)) != sorted(registry):
        raise ValueError("价格重取证券集合与输入不同")
    for row in rows:
        market, code = row["market"], row["code"]
        item = registry[(market, code)]
        expected = item["series"][-2:]
        fresh = [
            (r["date"], r["source_close"])
            for r in row["checked"]
            if r["source_close"] is not None
        ]
        by_source = (
            sw.SOURCE
            if item["group"] == "shenwan"
            else observations.source_url(market, code, expected[0][0], expected[-1][0])
        )
        if row.get("detail"):
            url = item["source_url"]
        elif market == "a_share" and item["group"] != "shenwan":
            valid_urls = {
                observations.source_url(
                    market,
                    code,
                    (date.fromisoformat(expected[0][0]) - timedelta(days=s)).isoformat(),
                    expected[-1][0],
                )
                for s in (0, 1, 2, 3)
            }
            url = row.get("source_url") if row.get("source_url") in valid_urls else by_source
        else:
            url = by_source
        if row != compare_levels(market, item, expected, fresh, url, row.get("detail")):
            raise ValueError(f"价格重取回执计算不符 {code}")
    second = receipt["index_second_sources"]
    if sorted(keys(second)) != sorted(
        k for k, item in registry.items() if item["group"] == "market_index"
    ):
        raise ValueError("二次核价指数集合不同")
    for row in second:
        market, code = row["market"], row["code"]
        item = registry[(market, code)]
        data = clean_rows(row.get("source_closes", []), item["series"][-1][0], 2, (1,))
        rebuilt = index_comparison(
            market,
            item,
            inputs["markets"][market]["calendar"],
            dict(data),
            row.get("detail"),
        )
        if row != rebuilt:
            raise ValueError(f"第二行情来源与重新计算结果不符 {code}")
    return receipt


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "action",
        choices=("refresh", "check", "samples", "source-check", "check-quotes", "replay-hk", "replay-us"),
    )
    p.add_argument("--market", choices=tuple(ANCHORS))
    p.add_argument("--code")
    p.add_argument("--target", choices=("absolute", "excess"))
    p.add_argument("--horizon", type=int, choices=HORIZONS)
    p.add_argument("--known-at", type=datetime.fromisoformat, help="封存回放的实际查询截点，须带时区")
    args = p.parse_args()
    replay = {"replay-hk": replay_frozen_hk, "replay-us": replay_frozen_us}.get(args.action)
    if replay:
        if not args.known_at or any((args.market, args.code, args.target, args.horizon)):
            p.error(f"{args.action} 只接受 --known-at 及含时区的截点")
        print(json.dumps(replay(ROOT, args.known_at), ensure_ascii=False, indent=2))
    elif args.known_at:
        p.error("--known-at 只用于封存回放")
    elif args.action in ("source-check", "check-quotes"):
        receipt = (
            source_check() if args.action == "source-check" else verify_saved_quotes()
        )
        counts = Counter(row["status"] for row in receipt["rows"])
        print(
            dict(counts),
            [(r["name"], r["status"]) for r in receipt["index_second_sources"]],
        )
        if (
            counts["missing"]
            or counts["revised"]
            or any(
                r["status"] not in ("match", "level_difference_only")
                for r in receipt["index_second_sources"]
            )
        ):
            raise SystemExit(1)
    elif args.action == "samples":
        if not all((args.market, args.code, args.target, args.horizon)):
            p.error("samples 需要 market、code、target 和 horizon")
        with state_read_lock(ROOT):
            saved = json.loads((ROOT / REPORT).read_bytes())
            inputs = read_inputs(ROOT, saved)
        rows = study(inputs, (args.market, args.code, args.target, args.horizon))
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        report = refresh() if args.action == "refresh" else verify_saved_audit()
        print(
            f"{len(report['rows'])} 项逐行方向检验；冻结输入 {report['input_sha256']}"
        )


if __name__ == "__main__":
    main()

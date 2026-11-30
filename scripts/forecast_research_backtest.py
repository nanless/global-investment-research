"""Expanding-window research comparisons using completed local trading sessions only."""

from __future__ import annotations

import json
import math
from collections import deque
from datetime import date
from pathlib import Path
from random import Random

MARKETS = {
    "a_share": ("沪深300", "idx_sh000300"),
    "hk_stock": ("恒生指数", "idx_hkHSI"),
    "us_stock": ("标普500", "idx_SPX"),
}
WARMUP = 60


def pct(new: float, old: float) -> float:
    return (new / old - 1) * 100


class PriorPairs:
    """OLS with intercept and the identical training targets for the mean benchmark."""

    def __init__(self) -> None:
        self.n = 0
        self.x = self.y = self.xx = self.xy = 0.0

    def update(self, x: float, y: float) -> None:
        self.n += 1
        self.x += x
        self.y += y
        self.xx += x * x
        self.xy += x * y

    def estimate(self, x: float) -> tuple[float, float]:
        xbar, ybar = self.x / self.n, self.y / self.n
        var = self.xx - self.x * xbar
        slope = (self.xy - self.x * ybar) / var if var > 1e-12 else 0.0
        return ybar + slope * (x - xbar), ybar


def summarize(market: str, target: str, model: str, losses: list, group_size: int) -> dict:
    if not losses:
        return {"market": market, "target": target, "model": model, "status": "insufficient",
                "benchmark": "仅用当时已完成样本的历史均值", "n_test": 0, "n_predictions": 0,
                "metric": "均方误差（百分点平方）", "skill_pct": None,
                "start": None, "end": None, "baseline_error": None, "model_error": None,
                "subperiods": [], "block_skill_interval_pct": None}
    m = sum(row[2] for row in losses) / len(losses)
    b = sum(row[3] for row in losses) / len(losses)
    return {"market": market, "target": target, "model": model, "status": "evaluated",
            "benchmark": "仅用当时已完成样本的历史均值",
            "metric": "均方误差（百分点平方）", "n_test": len(losses),
            "n_predictions": len(losses) * group_size, "n_series": group_size,
            "start": losses[0][0], "end": losses[-1][1], "warmup": WARMUP,
            "model_error": round(m, 8), "baseline_error": round(b, 8),
            "skill_pct": round((1 - m / b) * 100, 4) if b > 0 else None,
            "subperiods": subperiods(losses), "block_skill_interval_pct": block_skill_interval(losses)}


def subperiods(losses: list) -> list:
    mid = len(losses)//2
    out = []
    for period in (losses[:mid],losses[mid:]):
        if period:
            model = sum(row[2] for row in period)
            base = sum(row[3] for row in period)
            out.append({"start":period[0][0],"end":period[-1][1],"n_test":len(period),
                        "skill_pct":round(100*(1-model/base),4) if base else None})
    return out


def block_skill_interval(losses: list) -> list | None:
    """Paired circular-block resampling: keep each origin's two errors together."""
    size = len(losses)
    block = 5
    if size < 5*block:
        return None
    rng = Random(6502)
    samples = []
    lengths = [block]*(size//block)
    if size%block:
        lengths.append(size%block)
    for _ in range(1500):
        model = baseline = 0.0
        for length in lengths:
            start = rng.randrange(size)
            for step in range(length):
                row = losses[(start+step)%size]
                model += row[2]
                baseline += row[3]
        if baseline:
            samples.append(100*(1-model/baseline))
    if len(samples) != 1500:
        return None
    samples.sort()
    return [round(samples[int(p*len(samples))],4) for p in (.025,.975)]


def clean_rows(rows: list, as_of_date: str, width: int, value_columns: tuple) -> list:
    """Refuse malformed or out-of-order series rather than silently reordering inputs."""
    valid, previous = [], ""
    for row in rows:
        if not isinstance(row, list) or len(row) < width:
            raise ValueError("行情行字段不齐")
        day = date.fromisoformat(row[0]).isoformat()
        if day <= previous:
            raise ValueError("行情日期重复或未升序")
        previous = day
        if day <= as_of_date:
            for i in value_columns:
                if type(row[i]) not in (int, float) or not math.isfinite(row[i]) or row[i] <= 0:
                    raise ValueError(f"{day} 存在非法价格")
            valid.append(row)
    return valid


def market_runs(core: dict, last_date: str, observations: dict | None = None) -> list:
    out = []
    for market, (name, code) in MARKETS.items():
        bars = clean_rows(core["series"][code]["bars"], last_date, 5, (1, 4))
        calendar = None
        if observations is not None:
            bench = observations["markets"][market]["benchmark"]["series"]
            calendar = {r[0]:i for i,r in enumerate(clean_rows(bench,last_date,2,(1,)))}
        for intraday in (False, True):
            stat, losses = PriorPairs(), []
            for older, prev, now in zip(bars, bars[1:], bars[2:]):
                if calendar is not None:
                    ranks = [calendar.get(row[0]) for row in (older,prev,now)]
                    if None in ranks or not ranks[2] == ranks[1]+1 == ranks[0]+2:
                        continue
                x = pct(prev[4], older[4])
                actual = pct(now[4], now[1]) if intraday else pct(now[1], prev[4])
                if stat.n >= WARMUP:
                    forecast, baseline = stat.estimate(x)
                    losses.append((now[0], now[0], (actual-forecast)**2, (actual-baseline)**2))
                stat.update(x, actual)
            target = name + ("开盘至收盘收益" if intraday else "前收至次日开盘收益")
            out.append(summarize(market, target, "上个交易日指数涨幅的一元线性回归", losses, 1))
    return out


def sector_runs(observations: dict, last_date: str) -> list:
    """5/20-session excess return. Training labels are disclosed only at their endpoint.

    Non-overlapping test windows and equal weights across sectors give one loss per
    origin. Any missing local session invalidates the window for the entire panel.
    """
    out = []
    for market in MARKETS:
        panel = observations["markets"][market]
        bench = clean_rows(panel["benchmark"]["series"], last_date, 2, (1,))
        dates = [r[0] for r in bench]
        benchmark = dict(bench)
        prices = [dict(clean_rows(s["series"], last_date, 2, (1,))) for s in panel["sectors"]]
        if not prices:
            raise ValueError(f"{market} 缺少行业序列")
        valid = [all(day in values for values in prices) for day in dates]
        for h in (5, 20):
            stats = [PriorPairs() for _ in prices]
            pending, losses = deque(), []
            last_test_end = -1
            for i in range(20, len(dates) - h):
                while pending and pending[0][0] <= i:
                    _, completed = pending.popleft()
                    for stat, (x, y) in zip(stats, completed):
                        stat.update(x, y)
                # Missing future observations prevent scoring; the fixed test grid
                # still advances regardless of how profitable the outcome was.
                eligible = stats[0].n >= WARMUP and i >= last_test_end
                if eligible:
                    last_test_end = i + h
                if not all(valid[i-20:i+h+1]):
                    continue
                start, origin, end = dates[i-20], dates[i], dates[i+h]
                past_b = pct(benchmark[origin], benchmark[start])
                next_b = pct(benchmark[end], benchmark[origin])
                completed = []
                error = baseline_error = 0.0
                for values, stat in zip(prices, stats):
                    x = pct(values[origin], values[start]) - past_b
                    y = pct(values[end], values[origin]) - next_b
                    completed.append((x, y))
                    if eligible:
                        prediction, mean = stat.estimate(x)
                        error += (prediction - y)**2
                        baseline_error += (mean - y)**2
                pending.append((i+h, completed))
                if eligible:
                    losses.append((origin, end, error/len(prices), baseline_error/len(prices)))
            out.append(summarize(market, f"行业相对本地宽基的未来 {h} 个交易日收益",
                                 "各行业过去 20 日相对强弱的一元线性回归", losses, len(prices)))
    return out


def run_backtests(root: Path, as_of_date: str) -> list:
    state = root / "equity/state"
    core = json.loads((state / "klines/core.json").read_text(encoding="utf-8"))
    observations = json.loads((state / "market_observations.json").read_text(encoding="utf-8"))
    return market_runs(core, as_of_date, observations) + sector_runs(observations, as_of_date)

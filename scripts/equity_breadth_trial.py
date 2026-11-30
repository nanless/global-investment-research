"""同一批测试日期上比较历史频率、个股趋势、剔除自身的市场宽度与相对强弱。"""

from __future__ import annotations

from collections import defaultdict, deque
from hashlib import sha256
import json
from math import fsum
from pathlib import Path

if __package__:
    from . import equity_stock_accuracy as stock
else:
    import equity_stock_accuracy as stock


def samples(prices, benchmark, others, calendar):
    # Store an outcome only after its terminal close predates the new signal close.
    buckets = [[0, 0] for _ in range(4)]
    trends = [[0, 0] for _ in range(2)]
    wins = total = 0
    pending = deque()
    result = {}
    for i in range(stock.LOOKBACK, len(calendar) - 1):
        while pending and pending[0][0] < i:
            _, bucket, trend, outcome = pending.popleft()
            for counter in (buckets[bucket], trends[trend]):
                counter[0] += 1
                counter[1] += outcome
            wins += outcome
            total += 1
        window = prices[i - stock.LOOKBACK : i + 1]
        if None in window or others[i] is None or prices[i + 1] is None:
            continue
        first, now = window[0], window[-1]
        trend = int(now > first)
        relative = int(now * benchmark[i - stock.LOOKBACK] > first * benchmark[i])
        bucket = int(others[i]) * 2 + relative
        outcome = int(prices[i + 1] > now)
        if total >= stock.WARMUP:
            baseline = (wins + 1) / (total + 2)

            def probability(counter):
                return (counter[1] + stock.SHRINKAGE * baseline) / (
                    counter[0] + stock.SHRINKAGE
                )

            p = (baseline, probability(trends[trend]), probability(buckets[bucket]))
            result[calendar[i]] = [(v - outcome) ** 2 for v in p] + [
                int((v > 0.5) == outcome) for v in p
            ]
        pending.append((i + 1, bucket, trend, outcome))
    return result


def other_breadth(changes, counts, winners):
    """Use at least 30 other stocks; breadth is a strict majority of advancing stocks."""
    return [
        (
            None
            if n - int(x is not None) < 30
            else 2 * (w - int(x is True)) > n - int(x is not None)
        )
        for x, n, w in zip(changes, counts, winners)
    ]


def scores(pack, market, alternate):
    dates, benchmark = map(list, zip(*pack["markets"][market]["series"]))
    series = []
    changes = []
    for key, item in sorted(pack["stocks"].items()):
        if item["roster_market"] != market:
            continue
        by_day = (
            {r[0]: r[2] for r in item["alternate"]["series"]}
            if alternate
            else dict(item["series"])
        )
        levels = [by_day.get(day) for day in dates]
        series.append(levels)
        changes.append(
            [None]
            + [
                b > a if a is not None and b is not None else None
                for a, b in zip(levels, levels[1:])
            ]
        )
    counts = [sum(v is not None for v in row) for row in zip(*changes)]
    winners = [sum(v is True for v in row) for row in zip(*changes)]
    daily = defaultdict(list)
    for prices, change in zip(series, changes):
        breadth = other_breadth(change, counts, winners)
        for day, values in samples(prices, benchmark, breadth, dates).items():
            daily[day].append(values)
    means = [
        [fsum(col) / len(col) for col in zip(*daily[date])] for date in sorted(daily)
    ]

    def summary(values):
        return (
            [round(fsum(col) / len(col), 7) for col in zip(*values)] if values else []
        )

    mid = len(means) // 2
    return dict(
        market=market,
        source="雅虎财经" if alternate else "腾讯",
        n=len(means),
        observations=sum(map(len, daily.values())),
        mean=summary(means),
        start=min(daily, default=None),
        end=max(daily, default=None),
        first=summary(means[:mid]),
        last=summary(means[mid:]),
    )


def run(root):
    meta = stock.read(root / stock.REPORT)
    digest = meta["inputs_sha256"]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("行情摘要无效")
    raw = (root / stock.ARCHIVE / (digest + ".json")).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("市场宽度试算输入被改动")
    pack = json.loads(raw)
    return [scores(pack, m, alt) for m in pack["markets"] for alt in (False, True)]


if __name__ == "__main__":
    print(
        json.dumps(
            run(Path(__file__).resolve().parents[1]), ensure_ascii=False, indent=2
        )
    )

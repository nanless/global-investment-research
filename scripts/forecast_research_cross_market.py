"""Align US overnight information with the next tradable Chinese equity session."""

from __future__ import annotations

from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from urllib.request import Request, urlopen

if __package__:
    from .forecast_research_backtest import PriorPairs, WARMUP, clean_rows, pct, summarize
else:
    from forecast_research_backtest import PriorPairs, WARMUP, clean_rows, pct, summarize

INPUT = Path("equity/state/forecast_research_cross_market.json")
SOURCE = "https://www.csindex.com.cn/csindex-home/perf/index-perf"


def get_inputs(root: Path, fetched_at: datetime) -> dict:
    state = root / "equity/state"
    core = json.loads((state / "klines/core.json").read_text())["series"]
    cn = json.loads((state / "market_observations.json").read_text())["markets"]["a_share"]
    end = cn["benchmark"]["series"][-1][0]
    first = min(core[key]["bars"][0][0] for key in ("idx_SPX", "idx_SOX"))
    target_start = (date.fromisoformat(first) - timedelta(days=14)).isoformat()
    # Snap startDate to an actual A-share trading day so CSI index-perf never
    # receives a public holiday and synthesizes a duplicate next-session bar.
    prior_cn = [d for d, _ in cn["benchmark"]["series"] if d <= target_start]
    start = prior_cn[-1] if prior_cn else target_start

    def get(code):
        url = f"{SOURCE}?indexCode={code}&startDate={start.replace('-', '')}&endDate={end.replace('-', '')}"
        req = Request(url, headers={"Referer": "https://www.csindex.com.cn/", "User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=15) as response:
            payload = json.load(response)
        rows = []
        for r in payload["data"]:
            day = datetime.strptime(r["tradeDate"], "%Y%m%d").date().isoformat()
            if r["indexCode"] != code or not start <= day <= end or not r["low"] <= r["open"] <= r["high"]:
                raise ValueError(f"中证 {code} 日期范围、品种或开盘口径不符")
            rows.append([day, r["open"], r["close"]])
        rows = clean_rows(sorted(rows), end, 3, (1,2))
        required = {d for d, _ in cn["benchmark"]["series"] if start <= d <= end}
        if not rows or {d for d, _, _ in rows} != required:
            raise ValueError(f"中证 {code} 未覆盖预期的交易日")
        return code, {"source_url": url, "rows": rows}
    with ThreadPoolExecutor(max_workers=2) as pool:
        series = dict(pool.map(get, ("000985","000993")))
    return {"schema_version": 1, "retrieved_at": fetched_at.isoformat(timespec="seconds"),
            "start": start, "end": end, "columns": ["date","open","close"], "series": series}


def run(core: dict, data: dict, last_date: str) -> list:
    us_returns = []
    for key in ("idx_SOX", "idx_SPX"):
        bars = clean_rows(core["series"][key]["bars"], last_date, 5, (1,4))
        us_returns.append({b[0]: pct(b[4], a[4]) for a,b in zip(bars,bars[1:])})
    # A series with a missing US trading date cannot be paired across that gap.
    if set(us_returns[0]) != set(us_returns[1]):
        raise ValueError("费城半导体与标普交易日不一致，暂停配对")
    us_dates = sorted(us_returns[0])
    series = data["series"]
    broad = clean_rows(series["000985"]["rows"], last_date, 3, (1,2))
    tech = clean_rows(series["000993"]["rows"], last_date, 3, (1,2))
    if [r[0] for r in broad] != [r[0] for r in tech]:
        raise ValueError("中证信息与中证全指交易日不一致")
    stats, scores = [PriorPairs(), PriorPairs()], [[], []]
    for i in range(1, len(broad)):
        last, today = broad[i-1][0], broad[i][0]
        # NY date is >= previous China date and < current China date. Missing US
        # holiday and multi-session China closure are excluded rather than filled.
        if not us_dates or last < us_dates[0]:
            continue
        lo, hi = bisect_left(us_dates, last), bisect_left(us_dates, today)
        if hi-lo != 1:
            continue
        us_day = us_dates[lo]
        x = us_returns[0][us_day] - us_returns[1][us_day]
        overnight = pct(tech[i][1], tech[i-1][2]) - pct(broad[i][1], broad[i-1][2])
        intraday = pct(tech[i][2],tech[i][1]) - pct(broad[i][2],broad[i][1])
        for stat, losses, y in zip(stats,scores,(overnight,intraday)):
            if stat.n >= WARMUP:
                f, b = stat.estimate(x)
                losses.append((today,today,(f-y)**2,(b-y)**2))
            stat.update(x,y)
    return [dict(summarize("a_share", "中证信息相对全指"+name, "美国前一有效收盘的费半减标普收益", losses,1),
                 n_pairs=stat.n, sample_type="exploratory")
            for name, losses, stat in zip(("隔夜开盘收益","开盘至收盘收益"),scores,stats)]

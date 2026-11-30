"""申万一级行业日表。原始指标按交易日保存，修订以实际采集时刻追加。"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from statistics import mean
from urllib.parse import urlencode
from urllib.request import Request

if __package__:
    from . import research_http
    from .market_observations import fetch_series
    from .state_transaction import install_locked, state_write_lock
else:
    import research_http
    from market_observations import fetch_series
    from state_transaction import install_locked, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
FILE = Path("equity/state/a_share_industries.json")
SOURCE = (
    "https://www.swsresearch.com/institute-sw/api/index_analysis/index_analysis_report/"
)
CST = timezone(timedelta(hours=8))
# Values in the stored row arrays, in source units. Ratios and changes use percentage points.
FIELDS = ("closeindex", "markup", "pe", "pb", "turnoverrate", "bargainsumrate", "dp")
INDUSTRIES = 31


def _number(value):
    if value in (None, "", "--", "—", "-"):
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("申万日表含无效数值")
    return result


def fetch(start: date, end: date):
    rows, names = {}, {}
    count = None
    seen_rows = 0
    page = 1
    while True:
        params = {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "page": page,
            "page_size": 500,
            "index_type": "一级行业",
            "swindexcode": "all",
            "type": "DAY",
        }
        req = Request(
            SOURCE + "?" + urlencode(params),
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://www.swsresearch.com/institute_sw/allIndex/analysisIndex",
            },
        )
        payload = json.loads(research_http.read(req, timeout=25))
        if str(payload.get("code")) != "200":
            raise ValueError("申万指数日表请求未成功")
        data = payload["data"]
        if count is None:
            count = data["count"]
        if data["count"] != count:
            raise ValueError("分页期间行数变化，请重取整个窗口")
        for item in data["results"]:
            day = date.fromisoformat(item["bargaindate"][:10])
            code, name = item["swindexcode"], item["swindexname"]
            if not start <= day <= end or not code.isdigit() or not name:
                raise ValueError("申万日期或行业标识不符")
            bucket = rows.setdefault(day.isoformat(), {})
            if code in bucket or names.setdefault(code, name) != name:
                raise ValueError("申万分页重复或行业分类在请求区间内有变更")
            bucket[code] = [_number(item[field]) for field in FIELDS]
        seen_rows += len(data["results"])
        if not data.get("next"):
            break
        if not data["results"] or seen_rows >= count:
            raise ValueError("申万分页不完整")
        page += 1
    if not count or seen_rows != count:
        raise ValueError("申万未返回完整的行业日表")
    validate_days(rows, names)
    benchmark = fetch_series("a_share", "000985", start.isoformat(), end.isoformat())
    official = [day for day, _ in benchmark["series"]]
    if set(rows).difference(official):
        raise ValueError("申万有中证未确认的交易日")
    return names, rows, official, benchmark["source_url"]


def trading_dates(store, *, known_at=None, through=None):
    dates = set()
    for batch in store["vintages"]:
        if (
            known_at is None
            or datetime.fromisoformat(batch["retrieved_at"]) <= known_at
        ):
            dates.update(batch.get("exchange_sessions", []))
    return sorted(d for d in dates if through is None or d <= through)


def validate_days(rows, names):
    if len(names) != INDUSTRIES:
        raise ValueError("申万一级行业数量不完整")
    for day, sectors in rows.items():
        date.fromisoformat(day)
        if set(sectors) != set(names):
            raise ValueError(f"{day} 行业不完整")
        for values in sectors.values():
            if not isinstance(values, list) or len(values) != len(FIELDS):
                raise ValueError("申万日表字段数量不符")
            if any(
                v is not None and (type(v) not in (float, int) or not math.isfinite(v))
                for v in values
            ):
                raise ValueError("申万日表数值无效")
            if values[0] is None or values[0] <= 0 or values[1] is None:
                raise ValueError("缺收盘或涨跌幅")


def materialize(store, *, known_at=None, through=None):
    """known_at limits actual imports; through independently limits market observation dates."""
    if known_at is not None and known_at.utcoffset() is None:
        raise ValueError("历史回放需要带时区的采集截点")
    days = {}
    for batch in store["vintages"]:
        if (
            known_at is None
            or datetime.fromisoformat(batch["retrieved_at"]) <= known_at
        ):
            days.update(
                {
                    d: values
                    for d, values in batch["days"].items()
                    if through is None or d <= through
                }
            )
    return days


def validate(store):
    if (
        store["fields"] != list(FIELDS)
        or store["schema_version"] != 1
        or not store["vintages"]
    ):
        raise ValueError("申万日表格式不符")
    last = None
    for batch in store["vintages"]:
        stamp = datetime.fromisoformat(batch["retrieved_at"])
        if not stamp.utcoffset() == timedelta(hours=8) or (
            last is not None and stamp <= last
        ):
            raise ValueError("申万采集版本时间无效")
        validate_days(batch["days"], store["industries"])
        sessions = batch.get("exchange_sessions", [])
        if not isinstance(sessions, list) or sorted(set(sessions)) != sessions:
            raise ValueError("中证交易日清单无效")
        if sessions and not batch.get("calendar_source_url", "").startswith(
            "https://www.csindex.com.cn/"
        ):
            raise ValueError("缺少中证交易日原件")
        if (not batch["days"] and not sessions) or any(
            datetime.combine(date.fromisoformat(d), time(15, 0), tzinfo=CST) > stamp
            for d in (*batch["days"], *sessions)
        ):
            raise ValueError("申万版本有未发生的观察")
        last = stamp


def refresh(root, start, end):
    from_time = datetime.now(CST)
    if (
        start > end
        or end > from_time.date()
        or (end == from_time.date() and from_time.time() < time(15, 15))
    ):
        raise ValueError("收盘后才能登记当日的行业日表")
    names, rows, sessions, calendar_url = fetch(start, end)
    path = root / FILE
    with state_write_lock(root):
        store = (
            json.loads(path.read_text())
            if path.exists()
            else {
                "schema_version": 1,
                "source_url": SOURCE,
                "fields": list(FIELDS),
                "industries": names,
                "vintages": [],
            }
        )
        if store["industries"] != names:
            raise ValueError("行业分类变动需登记新版本")
        previous = materialize(store)
        if any(
            start.isoformat() <= day <= end.isoformat() and day not in rows
            for day in previous
        ):
            raise ValueError("数据源遗漏了已观测交易日")
        updates = {
            day: sectors
            for day, sectors in rows.items()
            if previous.get(day) != sectors
        }
        new_sessions = sorted(set(sessions).difference(trading_dates(store)))
        if updates or new_sessions:
            if (
                store["vintages"]
                and datetime.fromisoformat(store["vintages"][-1]["retrieved_at"])
                > from_time
            ):
                raise ValueError("另一采集已先写入新版本，请重取")
            store["vintages"].append(
                {
                    "retrieved_at": datetime.now(CST).isoformat(),
                    "days": updates,
                    "exchange_sessions": new_sessions,
                    "calendar_source_url": calendar_url,
                }
            )
            validate(store)
            install_locked(
                root,
                [
                    (
                        path,
                        (
                            json.dumps(
                                store,
                                ensure_ascii=False,
                                separators=(",", ":"),
                                sort_keys=True,
                            )
                            + "\n"
                        ).encode(),
                    )
                ],
            )
    return len(rows), len(updates)


def _ranks(values):
    """Average ranks for ties, scaled to [0, 1]."""
    ordered = sorted(values, key=values.get)
    result = {}
    i = 0
    while i < len(ordered):
        j = i + 1
        while j < len(ordered) and values[ordered[j]] == values[ordered[i]]:
            j += 1
        rank = (i + j - 1) / (2 * max(1, len(ordered) - 1))
        result.update({code: rank for code in ordered[i:j]})
        i = j
    return result


def industry_view(store, *, through=None, known_at=None):
    days = materialize(store, through=through, known_at=known_at)
    if not days:
        return None
    dates = trading_dates(store, through=through, known_at=known_at)
    latest = max(days)
    i = dates.index(latest) if latest in dates else -1
    rows = []
    for code, name in sorted(store["industries"].items()):
        close, change, pe, pb, turnover, share, dividend = days[latest][code]

        def move(lag):
            return (
                (close / days[dates[i - lag]][code][0] - 1) * 100
                if i >= lag and dates[i - lag] in days
                else None
            )

        rows.append(
            dict(
                code=code,
                name=name,
                change=change,
                five=move(5),
                twenty=move(20),
                pe=pe,
                pb=pb,
                turnover=turnover,
                share=share,
                dividend=dividend,
            )
        )
    return {
        "date": latest,
        "sessions": len(days),
        "exchange_sessions": len(dates),
        "missing_sessions": sorted(set(dates).difference(days)),
        "rows": sorted(rows, key=lambda r: -r["change"]),
    }


def _rank_ic(order, returns):
    y = _ranks(returns)
    xs, ys = list(order.values()), list(y.values())
    mx, my = mean(xs), mean(ys)
    denom = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((v - my) ** 2 for v in ys))
    return sum((order[k] - mx) * (y[k] - my) for k in y) / denom if denom else None


def evaluate(store, horizon):
    """Nonoverlapping holding windows. Rank features using only the signal date or earlier."""
    if not 1 <= horizon <= 60:
        raise ValueError("行业观察期须为 1 至 60 个交易日")
    days = materialize(store)
    dates = trading_dates(store)
    results = defaultdict(list)
    for i in range(60, len(dates) - horizon, horizon):
        # A return needs its two endpoints. Turnover needs each of the previous 20 sessions.
        if dates[i + horizon] not in days or any(
            d not in days for d in dates[i - 20 : i + 1]
        ):
            continue
        now = days[dates[i]]
        momentum, valuation, activity, outcomes = {}, {}, {}, {}
        for code, row in now.items():
            pe = row[2]
            hist = [days[d][code] for d in dates[i - 60 : i] if d in days]
            past_pe = [v[2] for v in hist if v[2] is not None and v[2] > 0]
            turns = [v[4] for v in hist[-20:] if v[4] is not None]
            if (
                pe is None
                or pe <= 0
                or len(past_pe) < 30
                or row[4] is None
                or len(turns) != 20
                or mean(turns) <= 0
            ):
                continue
            momentum[code] = row[0] / hist[-20][0] - 1
            valuation[code] = sum(x > pe for x in past_pe) / len(past_pe)
            activity[code] = row[4] / mean(turns)
            outcomes[code] = 100 * (days[dates[i + horizon]][code][0] / row[0] - 1)
        if len(outcomes) < 12:
            continue
        mom, val, act = map(_ranks, (momentum, valuation, activity))
        blend = _ranks({k: (mom[k] + val[k] + act[k]) / 3 for k in outcomes})
        for name, order in (("20 日相对强弱", mom), ("强弱、估值和换手等权", blend)):
            ic = _rank_ic(order, outcomes)
            if ic is None:
                continue
            positions = sorted(order, key=lambda k: (order[k], k))
            n = len(positions) // 5
            spread = mean(outcomes[k] for k in positions[-n:]) - mean(
                outcomes[k] for k in positions[:n]
            )
            results[name].append(
                {
                    "signal_on": dates[i],
                    "ends_on": dates[i + horizon],
                    "n": len(positions),
                    "ic": ic,
                    "spread": spread,
                }
            )
    return {
        name: {
            "windows": len(rs),
            "mean_ic": mean(r["ic"] for r in rs),
            "spread": mean(r["spread"] for r in rs),
            "min_sectors": min(r["n"] for r in rs),
            "first": rs[0]["signal_on"],
            "last": rs[-1]["ends_on"],
        }
        for name, rs in results.items()
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="action", required=True)
    fetcher = sub.add_parser("refresh")
    fetcher.add_argument("--start", type=date.fromisoformat, required=True)
    fetcher.add_argument("--end", type=date.fromisoformat, required=True)
    sub.add_parser("check")
    args = ap.parse_args()
    if args.action == "refresh":
        n, changed = refresh(ROOT, args.start, args.end)
        print(f"已读取 {n} 个交易日，新增或有修订 {changed} 日")
    store = json.loads((ROOT / FILE).read_text())
    validate(store)
    print(
        json.dumps(
            {h: evaluate(store, h) for h in (5, 20)}, ensure_ascii=False, indent=2
        )
    )


if __name__ == "__main__":
    main()

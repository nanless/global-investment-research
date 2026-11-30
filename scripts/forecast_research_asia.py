"""Test prior-session Asian equity returns against the next A-share information sector session."""

from __future__ import annotations

from collections import Counter, deque
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

if __package__:
    from .forecast_research_backtest import PriorPairs, WARMUP, clean_rows, pct, summarize
else:
    from forecast_research_backtest import PriorPairs, WARMUP, clean_rows, pct, summarize


SESSION_RULES = {
    "verified_from": "2026-04-13", "verified_through": "2026-11-27",
    "a_share_source": "https://english.sse.com.cn/start/trading/schedule/",
    "markets": {
        "idx_TOPIX": {
            "name": "日本东证 TOPIX", "zone": "Asia/Tokyo", "regular_close": "15:30",
            "hours_source": "https://www.jpx.co.jp/english/equities/trading/domestic/01.html",
            "data_source": "https://ts-api.cnbc.com/harmony/app/charts/1Y.json?symbol=.TOPX",
            "exceptions": {},
        },
        "idx_KS11": {
            "name": "韩国 KOSPI", "zone": "Asia/Seoul", "regular_close": "15:30",
            "hours_source": "https://global.krx.co.kr/contents/GLB/06/0602/0602010201/GLB0602010201T1.jsp",
            "data_source": "https://ts-api.cnbc.com/harmony/app/charts/1Y.json?symbol=.KS11",
            "exceptions": {"2026-11-19": {
                "close": "16:30", "source": "https://kind.krx.co.kr/external/2026/11/05/000141/20261105000216/99303.htm",
            }},
        },
    },
}


def preceding_weekday(day: date) -> date:
    previous = day-timedelta(days=1)
    while previous.weekday() > 4:
        previous -= timedelta(days=1)
    return previous


def run(core: dict, cn_data: dict, last_date: str, schedule: dict) -> list:
    broad = clean_rows(cn_data["series"]["000985"]["rows"],last_date,3,(1,2))
    tech = clean_rows(cn_data["series"]["000993"]["rows"],last_date,3,(1,2))
    if [r[0] for r in broad] != [r[0] for r in tech]:
        raise ValueError("中证信息与全指日期不齐，无法核对亚洲样本")
    shanghai = ZoneInfo("Asia/Shanghai")
    result = []
    for symbol in ("idx_TOPIX","idx_KS11"):
        foreign = schedule["markets"][symbol]
        bars = clean_rows(core["series"].get(symbol,{}).get("bars",[]),last_date,5,(4,))
        close_by_day = {r[0]:r[4] for r in bars}
        stats = [PriorPairs(),PriorPairs()]
        losses, audit = [[],[]], [[],[]]
        excluded = Counter()
        pending = deque()
        for i in range(1,len(broad)):
            signal_day, target_day = (date.fromisoformat(r[0]) for r in broad[i-1:i+1])
            signal = signal_day.isoformat()
            target = target_day.isoformat()
            prior = preceding_weekday(signal_day).isoformat()
            if prior < schedule["verified_from"] or target > schedule["verified_through"]:
                excluded["clock_outside_reviewed_period"] += 1
                continue
            if preceding_weekday(target_day) != signal_day:
                excluded["intervening_weekday_without_a_share_session"] += 1
                continue
            if signal not in close_by_day or prior not in close_by_day:
                excluded["missing_same_day_or_previous_weekday_foreign_close"] += 1
                continue
            clock = foreign["exceptions"].get(signal,{}).get("close",foreign["regular_close"])
            closed_local = datetime.combine(signal_day,time.fromisoformat(clock),ZoneInfo(foreign["zone"]))
            closed = closed_local.astimezone(shanghai)
            cutoff = datetime.combine(signal_day,time(15),shanghai)
            opening = datetime.combine(target_day,time(9,30),shanghai)
            if closed >= cutoff:
                excluded["foreign_close_at_or_after_cutoff"] += 1
                continue
            # A closing index at today's 15:00 cutoff has no independently
            # stamped release receipt. Train only on strictly earlier target dates.
            while pending and pending[0][0] < signal:
                _,past_feature,older_outcomes = pending.popleft()
                for stat,outcome in zip(stats,older_outcomes):
                    stat.update(past_feature,outcome)
            feature = pct(close_by_day[signal],close_by_day[prior])
            opening_excess = pct(tech[i][1],tech[i-1][2])-pct(broad[i][1],broad[i-1][2])
            intraday_excess = pct(tech[i][2],tech[i][1])-pct(broad[i][2],broad[i][1])
            for stat,loss,events,actual in zip(stats,losses,audit,(opening_excess,intraday_excess)):
                prediction,benchmark = stat.estimate(feature) if stat.n >= WARMUP else (None,None)
                if prediction is not None:
                    loss.append((target,target,(prediction-actual)**2,(benchmark-actual)**2))
                events.append({
                    "previous_foreign_date":prior, "foreign_date":signal, "target_date":target,
                    "foreign_close_cst":closed.isoformat(timespec="minutes"),
                    "a_share_cutoff_cst":cutoff.isoformat(timespec="minutes"),
                    "a_share_open_cst":opening.isoformat(timespec="minutes"),
                    "close_to_cutoff_minutes":int((cutoff-closed).total_seconds()/60),
                    "close_to_next_open_minutes":int((opening-closed).total_seconds()/60),
                    "feature_pct":round(feature,8), "actual_excess_pct":round(actual,8),
                    "prediction_pct":round(prediction,8) if prediction is not None else None,
                    "baseline_pct":round(benchmark,8) if benchmark is not None else None,
                    "prior_training_pairs":stat.n,
                })
            pending.append((target,feature,(opening_excess,intraday_excess)))
        for target,stat,loss,events in zip(("隔夜开盘收益","开盘至收盘收益"),stats,losses,audit):
            row = summarize("a_share","中证信息相对全指"+target,foreign["name"]+"在前一 A 股收盘前的日涨幅",loss,1)
            row.update(n_pairs=len(events),sample_type="exploratory",signal_symbol=symbol,
                       excluded_counts=dict(excluded), clock_reviewed_through=schedule["verified_through"],
                       clock_sources=[schedule["a_share_source"],foreign["hours_source"],
                                      *(r["source"] for r in foreign["exceptions"].values())],
                       signal_source=foreign["data_source"], vendor_delivery_delay_minutes=None,
                       timing_note="按交易所收盘时刻重建。公开日线仅保存交易日，报价商逐时点送达延迟未知。常规日外市收盘后内地仍交易半小时。只取前一内地交易日的信号。缺少相邻工作日即跳过，训练标签的交易日必须早于该信号日。",
                       samples=events)
            result.append(row)
    return result
